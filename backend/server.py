#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Штурвал — бэкенд-«посредник» между amoCRM и сайтом.
Токен хранится здесь, на сервере, и НЕ попадает в код сайта.
Запуск: python3 server.py   (или двойной клик по «Запустить-сервер.command»)
"""
import os, sys, json, time, threading, urllib.request, urllib.error, urllib.parse, hmac, hashlib, gzip, re, calendar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def _tune_process():
    """Настройки процесса ДО запуска потоков (Render Starter = 512 МБ, падаем при превышении)."""
    # журнал сразу уходит в Render: иначе print копится в буфере и при падении теряется
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except Exception:
        pass
    # glibc: без этого каждый поток заводит свою кучу, а большие буферы остаются в них после
    # освобождения, и память процесса только растёт. На Mac библиотеки нет — работаем как есть.
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        libc.mallopt(-8, 2)              # M_ARENA_MAX: не больше 2 куч на все потоки
        libc.mallopt(-3, 256 * 1024)     # M_MMAP_THRESHOLD: большие буферы сразу отдаём системе
        libc.mallopt(-1, 1024 * 1024)    # M_TRIM_THRESHOLD: свободную вершину кучи тоже
    except Exception:
        pass

_tune_process()

# Часовой пояс — Бишкек (UTC+6). Чтобы «сегодня», время сообщений, явка, касса
# и отчёты считались по бишкекскому времени, а не по времени сервера (UTC).
os.environ["TZ"] = "Asia/Bishkek"
try:
    time.tzset()
except Exception:
    pass

# порт: локально 8787, на хостинге (Render и т.п.) берётся из переменной PORT
PORT = int(os.environ.get("PORT", "8787"))
HERE = os.path.dirname(os.path.abspath(__file__))

# --- читаем секрет (токен + поддомен) ---
def load_secret():
    cfg = {}
    path = os.path.join(HERE, "secret.env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    # переменные окружения имеют приоритет (понадобится для облака)
    # переменные окружения имеют приоритет (для облака/хостинга); .strip() убирает случайные пробелы/переносы
    def env(name):
        return os.environ.get(name, cfg.get(name, "")).strip()
    cfg["AMO_TOKEN"] = env("AMO_TOKEN")
    cfg["AMO_SUBDOMAIN"] = env("AMO_SUBDOMAIN")
    # 1С (Yaros DataGate) — товары/остатки/цены
    cfg["YAROS_URL"] = env("YAROS_URL")
    cfg["YAROS_LOGIN"] = env("YAROS_LOGIN")
    cfg["YAROS_PASS"] = env("YAROS_PASS")
    # ChatPlace — чаты (раньше читался только из файла, теперь и из окружения)
    cfg["CHATPLACE_KEY"] = env("CHATPLACE_KEY")
    # адрес метода создания товара в 1С (появится, когда программист сделает запись)
    cfg["YAROS_CREATE_URL"] = env("YAROS_CREATE_URL")
    # пароль владельца (видит всё). Если пусто — защита выключена.
    cfg["SITE_PASSWORD"] = env("SITE_PASSWORD")
    # логин владельца (необязателен; вход логин+пароль). Если пусто — владелец входит по паролю.
    cfg["OWNER_LOGIN"] = env("OWNER_LOGIN")
    # доп. пользователи с ролями (JSON-список): [{"login":"...","pw":"...","name":"...","sections":["chats"]}]
    cfg["USERS_JSON"] = env("USERS_JSON")
    # Приостановка доступа за неоплату (по компании/деплою). Пусто — работает как обычно;
    # "1"/"on" — стандартный текст; любой другой текст — показываем его.
    cfg["PAY_LOCK"] = env("PAY_LOCK")
    # ИИ-помощник магазина (Anthropic Claude)
    cfg["ANTHROPIC_API_KEY"] = env("ANTHROPIC_API_KEY")
    cfg["ANTHROPIC_MODEL"] = env("ANTHROPIC_MODEL") or "claude-haiku-4-5-20251001"
    # База данных Supabase (постоянное хранение)
    cfg["SUPABASE_URL"] = env("SUPABASE_URL")
    cfg["SUPABASE_KEY"] = env("SUPABASE_KEY")
    # Instagram напрямую (Meta Graph API) — без ChatPlace
    cfg["IG_VERIFY_TOKEN"] = env("IG_VERIFY_TOKEN") or "shturval-ig-2026"   # слово-пароль для webhook (вписать в Meta)
    cfg["IG_TOKEN"] = env("IG_TOKEN")            # токен доступа Instagram/страницы (заполнит владелец после настройки Meta)
    cfg["IG_APP_SECRET"] = env("IG_APP_SECRET")  # секрет приложения Meta (для проверки подписи и обновления токена)
    cfg["IG_ACCOUNT_ID"] = env("IG_ACCOUNT_ID")  # id бизнес-аккаунта Instagram
    # WhatsApp напрямую (WhatsApp Cloud API от Meta) — официальное подключение своего номера
    cfg["WA_VERIFY_TOKEN"] = env("WA_VERIFY_TOKEN") or "shturval-wa-2026"  # слово-пароль для webhook (вписать в Meta)
    cfg["WA_TOKEN"] = env("WA_TOKEN")            # постоянный токен (System User) с whatsapp_business_messaging
    cfg["WA_PHONE_ID"] = env("WA_PHONE_ID")      # id номера телефона (Phone number ID из кабинета Meta)
    cfg["WA_DISPLAY"] = env("WA_DISPLAY")        # как показывать номер в интерфейсе (необязательно, напр. «+996…»)
    cfg["WA_APP_SECRET"] = env("WA_APP_SECRET")  # секрет приложения Meta (проверка подписи); если пусто — берём IG_APP_SECRET
    # Авто Рент — приватное чтение таблицы аренды через сервисный аккаунт Google
    cfg["GOOGLE_SA_JSON"] = env("GOOGLE_SA_JSON")   # JSON сервис-аккаунта (читает таблицу)
    cfg["RENT_SHEET_ID"] = env("RENT_SHEET_ID") or "1dEUZijK02ho264jrMBmXBzAZf18ITmLCXVMkdvqLr28"
    # Реклама (Meta Marketing API — таргет прямо из «Штурвала»)
    cfg["META_ADS_TOKEN"] = env("META_ADS_TOKEN")    # токен системного пользователя (СЕКРЕТ) с ads_management
    cfg["META_AD_ACCOUNT"] = env("META_AD_ACCOUNT")  # id рекламного аккаунта (act_XXXX или просто число)
    cfg["META_PAGE_ID"] = env("META_PAGE_ID")        # id Страницы Facebook (реклама привязана к странице)
    cfg["META_IG_ID"] = env("META_IG_ID")            # id бизнес-аккаунта Instagram для рекламы (если пусто — берём IG_ACCOUNT_ID)
    cfg["IG_USERNAME"] = env("IG_USERNAME")          # ник Instagram (для ссылки по умолчанию)
    # Bizmart автопостинг — отдельный токен страницы Facebook (постоянный, не истекает)
    cfg["IG_TOKEN_BIZMART_KG"] = env("IG_TOKEN_BIZMART_KG")   # Page Access Token для @bizmart_kg
    cfg["IG_APP_SECRET_BIZMART_POSTING"] = env("IG_APP_SECRET_BIZMART_POSTING")  # секрет Instagram-приложения bizmart-posting-IG (OAuth подключения)
    cfg["BIZ_IG_USERNAME"] = env("BIZ_IG_USERNAME")   # аккаунт автопостинга по умолчанию (если пусто — bizmart_kg)
    cfg["TG_BOT_TOKEN"] = env("TG_BOT_TOKEN")        # токен Telegram-бота (для кросс-постинга)
    cfg["TG_CHANNEL_BIZMART"] = env("TG_CHANNEL_BIZMART")  # @канал или -100xxx Telegram
    cfg["TG_BOT_USERNAME"] = env("TG_BOT_USERNAME")       # @username бота (для показа)
    cfg["TG_WEBHOOK_SECRET"] = env("TG_WEBHOOK_SECRET")   # секрет вебхука Telegram (fail-closed при заданном)
    cfg["TG_REPORT_GROUP"] = env("TG_REPORT_GROUP")       # chat_id группы для «Ежедневного отчёта»
    # GPS-мониторинг автопарка (Wialon Remote API, хостинг GPS Realcom)
    cfg["WIALON_HOST"] = env("WIALON_HOST")
    cfg["WIALON_TOKEN"] = env("WIALON_TOKEN")
    # Личная ссылка на GPS-пульт (gps.html#k=...): смотреть карту без логина. Пусто — ссылка выключена.
    cfg["GPS_VIEW_KEY"] = env("GPS_VIEW_KEY")
    # Название компании для этого деплоя (мульти-тенант: bizmart / freeways / joru...)
    cfg["BRAND_NAME"] = env("BRAND_NAME") or "Штурвал"
    return cfg

CFG = load_secret()
BASE = "https://{}.amocrm.ru/api/v4".format(CFG.get("AMO_SUBDOMAIN", ""))

# --- Каждый ДЕПЛОЙ — либо одна компания, либо целая «ниша» одинаковых по типу компаний ---
# (см. NICHE_COMPANIES ниже). Бизмарт продолжает раздаваться через GitHub Pages/Vercel
# (index.html в корне репозитория, не трогаем). У каждого шаблона — свой файл
# backend/index_<имя>.html, полностью независимый от других (правка одного шаблона не
# задевает другой и физически не может задеть — на чужом деплое этого файла просто нет).
# Бренд в шапке — динамический, выставляется JS после логина по имени компании пользователя
# (см. applyUser в самих файлах), не хардкожен в <title>.
_INDEX_HTML_CACHE = None
def _index_html():
    global _INDEX_HTML_CACHE
    if _INDEX_HTML_CACHE is None:
        fname = "index_%s.html" % (NICHE_TEMPLATE or COMPANY_ID)
        per_company = os.path.join(HERE, fname)
        # Бизмарт: его кабинет живёт в КОРНЕВОМ index.html (он же на Vercel/Pages) — отдаём тот же
        # файл, чтобы адрес Render не показывал устаревшую копию. Другие компании — как раньше.
        root_html = os.path.join(HERE, "..", "index.html")
        if os.path.exists(per_company):
            path = per_company
        elif (not NICHE_TEMPLATE) and COMPANY_ID == BIZMART_ID and os.path.exists(root_html):
            path = root_html
        else:
            path = os.path.join(HERE, "index.html")
        try:
            with open(path, encoding="utf-8") as f:
                html = f.read()
        except Exception:
            html = "<h1>Штурвал</h1><p>index.html не найден рядом с server.py</p>"
        _INDEX_HTML_CACHE = html.encode("utf-8")
    return _INDEX_HTML_CACHE

# Сжатая копия и «отпечаток» (ETag) страницы кабинета — считаются один раз на процесс, как и
# сама страница. gzip: ~545 КБ → ~140 КБ по каналу; ETag: повторное открытие получает
# ответ 304 «не изменилось» без тела (браузер берёт страницу из своего кэша).
_INDEX_HTML_GZ = None
_INDEX_HTML_ETAG = ""
def _index_html_variants():
    global _INDEX_HTML_GZ, _INDEX_HTML_ETAG
    raw = _index_html()
    if _INDEX_HTML_GZ is None:
        _INDEX_HTML_ETAG = _etag_of(raw)
        _INDEX_HTML_GZ = gzip.compress(raw, 6)
    return raw, _INDEX_HTML_GZ, _INDEX_HTML_ETAG

def _etag_of(data):
    # слабый ETag: сжатая и несжатая версии — одна и та же страница; Cloudflare слабые не меняет
    return 'W/"%s"' % hashlib.sha1(data).hexdigest()[:20]

def _etag_match(header, etag):
    """Совпадает ли If-None-Match браузера с нашим ETag (сравнение без учёта W/, как велит HTTP)."""
    if not header or not etag:
        return False
    want = etag[2:] if etag.startswith("W/") else etag
    for t in header.split(","):
        t = t.strip()
        if t == "*":
            return True
        if t.startswith("W/"):
            t = t[2:]
        if t == want:
            return True
    return False

def _accepts_gzip(headers):
    """Умеет ли клиент gzip (Accept-Encoding: gzip, без q=0)."""
    try:
        ae = headers.get("Accept-Encoding") or ""
    except Exception:
        return False
    for part in ae.split(","):
        bits = [b.strip() for b in part.split(";")]
        if bits[0].lower() not in ("gzip", "x-gzip"):
            continue
        for b in bits[1:]:
            if b.replace(" ", "").lower() in ("q=0", "q=0.0", "q=0.00", "q=0.000"):
                return False
        return True
    return False

# --- пользователи и роли ---
# каждый пользователь: пароль -> {name, sections}. sections=["all"] = видит всё.
# разделы: dash, crm, chats, prod, sales, clients, market, analytics, fin, ai, set
COMPANY_ID = (os.environ.get("COMPANY_ID", "").strip() or "bizmart")   # компания этого деплоя (мульти-тенант: bizmart/freeways/joru)
# «Ниша» — несколько бизнесов одного типа делят один сервер (экономия на хостинге при
# масштабировании). Если задано — этот деплой обслуживает СПИСОК компаний, а не одну.
# Не задано → обычное поведение «1 деплой = 1 компания» (совместимость, Бизмарт/Valbreeze).
_NICHE_RAW = os.environ.get("NICHE_COMPANIES", "").strip()
NICHE_COMPANIES = [c.strip() for c in _NICHE_RAW.split(",") if c.strip()] if _NICHE_RAW else [COMPANY_ID]
NICHE_TEMPLATE = os.environ.get("NICHE_TEMPLATE", "").strip()   # какой index_<...>.html отдавать всем компаниям ниши

# --- приостановка за неоплату -------------------------------------------------
# Включается переменной окружения PAY_LOCK у КОНКРЕТНОГО деплоя (компании). Пока включена:
# главная отдаёт только уведомление об оплате, любой /api/* отвечает 402. Снять = убрать
# переменную и передеплоить (RESTORE/деплой), данные при этом не трогаются.
_PAY_LOCK_RAW = (CFG.get("PAY_LOCK", "") or "").strip()
PAY_LOCK = bool(_PAY_LOCK_RAW)
PAY_LOCK_MSG = ("Платёж не обработан. Чтобы продолжить, пожалуйста, произведите оплату."
                if _PAY_LOCK_RAW.lower() in ("1", "on", "true", "yes") else _PAY_LOCK_RAW)

def _paylock_page():
    """Страница-заглушка вместо кабинета: только уведомление, ничего кликабельного."""
    # первое предложение — крупным заголовком, остальное — пояснением под ним
    _head, _sub = PAY_LOCK_MSG, "Доступ к кабинету временно приостановлен."
    if ". " in PAY_LOCK_MSG:
        _head, _sub = PAY_LOCK_MSG.split(". ", 1)
        _head += "."
    return ("""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Доступ приостановлен</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
       background:#0e1621;color:#e8eef6;font:400 16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;padding:24px}
  .card{max-width:520px;width:100%;background:#16212e;border:1px solid #24313f;border-radius:18px;
        padding:40px 34px;text-align:center;box-shadow:0 18px 50px rgba(0,0,0,.35)}
  .ico{width:72px;height:72px;margin:0 auto 22px;border-radius:50%;background:#2a1d1d;border:1px solid #4a2a2a;
       display:flex;align-items:center;justify-content:center;font-size:34px}
  h1{margin:0 0 14px;font-size:23px;font-weight:600;letter-spacing:-.2px}
  p{margin:0 0 10px;color:#9fb0c3;font-size:16px}
  .note{margin-top:24px;padding-top:18px;border-top:1px solid #24313f;color:#6f8296;font-size:13.5px}
</style></head><body>
<div class="card">
  <div class="ico">🔒</div>
  <h1>__HEAD__</h1>
  <p>__SUB__</p>
  <div class="note">После поступления оплаты доступ восстановим — все данные сохранены.</div>
</div></body></html>"""
            .replace("__HEAD__", _head).replace("__SUB__", _sub)).encode("utf-8")

# Компания ТЕКУЩЕГО запроса (не всего процесса!) — важно внутри ниши, где один процесс
# обслуживает несколько компаний одновременно, каждая в своём потоке (ThreadingHTTPServer).
# Ставится один раз за запрос в общем /api/-шлюзе (do_GET/do_POST), сразу после входа.
_REQ = threading.local()
def _req_company():
    return getattr(_REQ, "company", None) or COMPANY_ID
# «Бизмарт» как ЛИТЕРАЛ (не COMPANY_ID!) — интеграции 1С/Meta-реклама принадлежат
# конкретно Бизмарту, а не «компании по умолчанию для этого деплоя». На отдельном
# сервисе (Valbreeze/joru) COMPANY_ID тоже равен "joru" — сравнение с COMPANY_ID
# там дало бы обратный результат (company==COMPANY_ID) и включило бы 1С вместо WB.
BIZMART_ID = "bizmart"
# Компании со своим складом на Supabase (без 1С и без Wildberries) — см. gg_* ниже.
# При заведении новой такой компании достаточно дописать её company_id сюда.
GG_CATALOG_COMPANIES = {"guzigold"}
def load_users():
    """Возвращает два индекса:
      users     — по паролю (обратная совместимость: вход только по паролю);
      by_login  — по логину в нижнем регистре (вход логин+пароль).
    Один и тот же объект пользователя кладём в оба индекса."""
    users = {}
    by_login = {}
    def _add(pw, info, login=""):
        info = dict(info)
        info["pw"] = pw
        info.setdefault("company", COMPANY_ID)   # к какой компании относится (мульти-тенант)
        if login:
            info["login"] = login
            by_login[login.lower()] = info
        if pw:
            users[pw] = info
    owner = CFG.get("SITE_PASSWORD", "").strip()
    if owner:
        _add(owner, {"name": "Владелец", "sections": ["all"], "role": "all"},
             CFG.get("OWNER_LOGIN", "").strip())
    raw = CFG.get("USERS_JSON", "").strip()
    if raw:
        try:
            for u in json.loads(raw):
                pw = (u.get("pw") or "").strip()
                if not pw:
                    continue
                _add(pw, {"name": u.get("name", "Сотрудник"),
                          "sections": u.get("sections", []),
                          "role": u.get("role", ""),
                          "department": u.get("department", ""),
                          "company": (u.get("company") or COMPANY_ID),
                          "owner": bool(u.get("owner")),
                          "plan_day": u.get("plan_day", 0),
                          "salary_month": u.get("salary_month", 0),
                          "daily_rate": u.get("daily_rate", 0),
                          "bonus_month": u.get("bonus_month", 0)},
                     (u.get("login") or "").strip())
        except Exception:
            pass
    # --- сотрудники, заведённые руководителем из интерфейса (таблица employees) ---
    # Перекрывают/дополняют записи из env. active=false → сотрудник «убран» (скрыт).
    try:
        # грузим сотрудников ТОЛЬКО компаний этого деплоя (одна — обычный режим, несколько —
        # ниша). Это и есть реальная изоляция логинов: чужой логин физически не существует
        # в процессе, который его компанию не обслуживает, даже если открыть чужую ссылку.
        _co_list = ",".join(urllib.parse.quote(c) for c in NICHE_COMPANIES)
        rows = _supa("GET", "employees", "?select=*&company_id=in.(%s)" % _co_list)
        for u in (rows or []):
            login = (u.get("login") or "").strip()
            if not login:
                continue
            ll = login.lower()
            old = by_login.get(ll)
            if not u.get("active", True):                 # «убрали» — спрятать
                if old:
                    by_login.pop(ll, None)
                    if old.get("pw"):
                        users.pop(old["pw"], None)
                continue
            secs = u.get("sections")
            if isinstance(secs, str):
                secs = [s.strip() for s in secs.split(",") if s.strip()]
            if not secs:
                secs = ["myday"]
            if old and old.get("pw"):                      # убрать старую парольную запись
                users.pop(old["pw"], None)
            # ВАЖНО: флаг владельца сохраняем из env-записи (USERS_JSON), даже если строка из
            # таблицы перекрывает (в employees колонки owner нет). Иначе смена пароля владельца
            # из интерфейса стирала бы его права (он попадал в обычные сотрудники).
            _owner_flag = bool(u.get("owner") or (old.get("owner") if old else False))
            _add((u.get("pw") or "").strip(),
                 {"name": u.get("name", "Сотрудник"), "sections": secs,
                  "role": u.get("role", ""), "department": u.get("department", ""),
                  "phone": u.get("phone", "") or "",
                  "company": (u.get("company_id") or COMPANY_ID),
                  "owner": _owner_flag,
                  "plan_day": u.get("plan_day", 0),
                  "salary_month": u.get("salary_month", 0),
                  "daily_rate": u.get("daily_rate", 0),
                  "bonus_month": u.get("bonus_month", 0),
                  "video_rate": u.get("video_rate", 0)},
                 login)
    except Exception:
        pass
    return users, by_login

USERS, USERS_BY_LOGIN = load_users()

def all_users():
    """Все пользователи без дублей. ВАЖНО: USERS ключуется по паролю, поэтому
    сотрудники с общим паролем там схлопываются в одного — берём по логину."""
    seen = set(); out = []
    for v in list(USERS_BY_LOGIN.values()) + list(USERS.values()):
        if id(v) in seen:
            continue
        seen.add(id(v)); out.append(v)
    return out

def company_users(co):
    """Пользователи одной компании (мульти-тенант). co=None → компания по умолчанию."""
    co = co or COMPANY_ID
    return [v for v in all_users() if (v.get("company") or COMPANY_ID) == co]

def _pkey(user):
    """Ключ зарплаты — логин (уникален). Если логина нет — имя (старое поведение)."""
    return (user.get("login") or user.get("name") or "").strip()

# --- пароли: новые храним хешем (pbkdf2), старые (открытый текст) ещё принимаем ---
def _hash_pw(pw):
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", (pw or "").encode("utf-8"), salt, 120000)
    return "pbkdf2$%s$%s" % (salt.hex(), dk.hex())

def _verify_pw(stored, pw):
    stored = str(stored or "")
    if not stored or not pw:
        return False
    if stored.startswith("pbkdf2$"):
        try:
            _, salt_hex, hash_hex = stored.split("$", 2)
            dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt_hex), 120000)
            return hmac.compare_digest(dk.hex(), hash_hex)
        except Exception:
            return False
    return hmac.compare_digest(stored, pw)   # старый формат — открытый текст

# какой раздел нужен для каждого data-эндпоинта (для проверки прав)
SECTION_OF = [
    ("/api/overview", "crm"),
    ("/api/inventory", "prod"), ("/api/products", "prod"),
    ("/api/categories", "prod"), ("/api/add-product", "prod"),
    ("/api/assortment", "sales"),
    ("/api/sales-history", "sales"), ("/api/sales", "sales"),
    ("/api/forecast", "sales"),
    ("/api/suppliers", "supl"), ("/api/expenses", "fin"),
    ("/api/rent", "rent"),
    ("/api/track", "rent"),
    ("/api/gps", "rent"),
    ("/api/market", "market"),
    ("/api/chats", "chats"), ("/api/chat", "chats"), ("/api/send", "chats"),
    ("/api/bot-feedback", "chats"),
    ("/api/ig/clients", "clients"), ("/api/wa/clients", "clients"),
    ("/api/ig/conversations", "chats"), ("/api/ig/thread", "chats"),
    ("/api/ig/reply", "chats"), ("/api/ig/accounts", "chats"),
    ("/api/ig/broadcast", "chats"), ("/api/ig/bot", "chats"), ("/api/ig/media", "chats"),
    ("/api/wa/conversations", "chats"), ("/api/wa/thread", "chats"),
    ("/api/wa/reply", "chats"), ("/api/wa/botreply", "chats"), ("/api/wa/accounts", "chats"),
    ("/api/wa/template", "chats"), ("/api/wa/broadcast", "chats"),
    ("/api/wa/media", "chats"), ("/api/wa/profile", "chats"), ("/api/wa/read", "chats"),
    ("/api/tg/conversations", "chats"), ("/api/tg/thread", "chats"), ("/api/tg/reply", "chats"),
    ("/api/tg/broadcast", "chats"), ("/api/tg/clients", "clients"),
    ("/api/assistant", "ai"),
    ("/api/ads", "ads"),
    ("/api/wborders", "sales"),
    ("/api/wbfinance", "fin"),
    # Guzi Gold — самостоятельный склад ювелирки (без 1С/WB), см. gg_* ниже
    ("/api/gg/products", "prod"), ("/api/gg/prices", "prod"),
    ("/api/gg/sales", "sales"), ("/api/gg/analytics", "sales"),
]

# Исправления для бота (обучение). Хранится в памяти процесса + дозапись в файл.
BOT_FEEDBACK = []

def _section_for(path):
    for pref, sec in SECTION_OF:
        if path.startswith(pref):
            return sec
    return None

def _can(user, section):
    if not user:
        return False
    s = user.get("sections", [])
    return "all" in s or section in s

def _allowed(user, path):
    # дашборд показывает сводку amoCRM → доступ к /api/overview даём и роли "dash", и "crm"
    if path.startswith("/api/overview"):
        return _can(user, "crm") or _can(user, "dash")
    # GPS-пульт: где сейчас машины видит только владелец кабинета или тот, кому дали право rent_gps
    if path.startswith("/api/gps"):
        s = (user or {}).get("sections", []) or []
        return bool((user or {}).get("owner")) or ("all" in s) or ("rent_gps" in s)
    # Авто Рент: доступ даёт «rent» (весь раздел) ИЛИ любое под-разрешение «rent_*» (отдельные вкладки)
    if path.startswith("/api/rent") or path.startswith("/api/track"):
        s = (user or {}).get("sections", [])
        return ("all" in s) or ("rent" in s) or any(str(x).startswith("rent_") for x in s)
    sec = _section_for(path)
    return (sec is None) or _can(user, sec)

# ====== ЭКОНОМИЯ ПАМЯТИ ======
# Render Starter даёт 512 МБ. Тяжёлое в процессе — снимки отчётов (тысячи товаров)
# и кэши медиа (байты фото/голосовых). Ниже — общие инструменты, чтобы держать их
# в узде: снимки лежат сжатыми, медиа вытесняются по объёму, а не по числу записей.

def _zput(obj):
    """Упаковать снимок для хранения в памяти: JSON + gzip. Python-объекты с тысячами
    строк занимают в разы больше своего же JSON, а текст жмётся ещё в несколько раз."""
    if obj is None:
        return None
    try:
        return gzip.compress(json.dumps(obj, ensure_ascii=False).encode("utf-8"), 1)
    except Exception:
        return obj      # не смогли упаковать — храним как есть, лишь бы не потерять данные

def _zget(blob):
    """Достать снимок обратно. Принимает и сжатые байты, и обычный объект."""
    if blob is None or not isinstance(blob, (bytes, bytearray)):
        return blob
    try:
        return json.loads(gzip.decompress(blob).decode("utf-8"))
    except Exception:
        return None

def _blob_len(v):
    """Размер значения кэша в байтах (для вытеснения по объёму)."""
    try:
        if isinstance(v, (bytes, bytearray)):
            return len(v)
        if isinstance(v, tuple):
            return sum(len(x) for x in v if isinstance(x, (bytes, bytearray)))
    except Exception:
        pass
    return 0

def _cap_bytes(cache, max_bytes, ts_of=None, keep_newer=0.0):
    """Вытесняет самые старые записи, пока суммарный объём кэша выше лимита.
    ts_of — как достать возраст записи; keep_newer — не трогать записи свежее N секунд."""
    try:
        total = sum(_blob_len(v) for v in cache.values())
        if total <= max_bytes:
            return
        now = time.time()
        items = list(cache.items())
        if ts_of:
            items.sort(key=lambda kv: ts_of(kv[1]))
        for k, v in items:
            if total <= max_bytes:
                break
            if ts_of and keep_newer and (now - ts_of(v)) < keep_newer:
                continue      # свежее не трогаем: его ещё не успели скачать
            total -= _blob_len(v)
            cache.pop(k, None)
    except Exception:
        pass

def _mem_release():
    """Вернуть освобождённую память операционной системе. Без этого Python держит
    арены у себя, и Render продолжает видеть высокий расход после тяжёлой операции."""
    try:
        import gc
        gc.collect()
    except Exception:
        pass
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)   # только Linux (Render); на Mac молча пропустим
    except Exception:
        pass


def _deep_size(obj, _seen=None, _depth=0):
    """Примерный вес структуры в байтах. _blob_len считает только двоичные
    данные, а кэши WB держат словари со списками строк — их он видит нулём."""
    import sys
    if _depth > 6:
        return 0
    if _seen is None:
        _seen = set()
    oid = id(obj)
    if oid in _seen:
        return 0
    _seen.add(oid)
    try:
        size = sys.getsizeof(obj)
        if isinstance(obj, dict):
            for k, v in obj.items():
                size += _deep_size(k, _seen, _depth + 1) + _deep_size(v, _seen, _depth + 1)
        elif isinstance(obj, (list, tuple, set)):
            for v in obj:
                size += _deep_size(v, _seen, _depth + 1)
        return size
    except Exception:
        return 0


def _mem_rss_mb():
    """Сколько памяти занимает процесс сейчас, МБ (для диагностики)."""
    try:
        with open("/proc/self/statm") as f:
            return round(int(f.read().split()[1]) * (os.sysconf("SC_PAGE_SIZE") / 1048576.0), 1)
    except Exception:
        pass
    try:   # macOS (сервер временно на Маке): /proc нет — спрашиваем ps, ответ в КБ
        import subprocess
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())],
                             capture_output=True, text=True, timeout=3).stdout
        return round(int(out.strip()) / 1024.0, 1)
    except Exception:
        return 0.0

# --- простой кэш на 60 секунд, чтобы не дёргать amoCRM лишний раз ---
_cache = {}
_cache_ttl = {}      # ключ -> его срок; нужен, чтобы выметать протухшее (ключи поиска не копились)
def cached(key, ttl, producer):
    now = time.time()
    ent = _cache.get(key)       # одно чтение: другой поток может выместь ключ между двумя
    if ent is not None and now - ent[0] < ttl:
        return ent[1]
    val = producer()
    _cache[key] = (now, val)
    _cache_ttl[key] = ttl
    if len(_cache) > 40:
        # ключи вида «mkt:<запрос>» иначе копятся до перезапуска: выметаем всё протухшее
        try:
            for k, (t, _v) in list(_cache.items()):
                if now - t > _cache_ttl.get(k, 3600):
                    _cache.pop(k, None); _cache_ttl.pop(k, None)
        except Exception:
            pass
    return val


def _par(*fns):
    """Выполнить независимые чтения одновременно (каждое ждёт сеть, а не процессор) и дождаться
    всех. Возвращает [(результат, ошибка), ...] в том же порядке. Контекст запроса (_REQ:
    компания, прокат) передаётся в потоки, как если бы функции вызывались по очереди."""
    ctx = dict(getattr(_REQ, "__dict__", {}) or {})
    out = [(None, None)] * len(fns)
    def run(i, f):
        try:
            for k, v in ctx.items():
                setattr(_REQ, k, v)
            out[i] = (f(), None)
        except Exception as e:
            out[i] = (None, e)
    ths = [threading.Thread(target=run, args=(i, f), daemon=True) for i, f in enumerate(fns)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return out

# --- АВТО РЕНТ: приватное чтение таблицы аренды авто через сервисный аккаунт ---
def _rent_clean(s):
    return (str(s) if s is not None else "").replace("\xa0", " ").strip()

def _rent_rows(values, keys, n, must_idx):
    out = []
    for r in values:
        rr = [_rent_clean(r[i]) if i < len(r) else "" for i in range(n)]
        if not any(rr[j] for j in must_idx):
            continue
        out.append(dict(zip(keys, rr)))
    return out

def rent_fetch():
    """Читает таблицу «Аренда авто — учёт» сервис-аккаунтом и собирает JSON.
    Данные отдаются только через /api/rent за логином — в публичный код сайта не попадают."""
    sa_raw = CFG.get("GOOGLE_SA_JSON", "").strip()
    if not sa_raw:
        return {"error": "Не настроен доступ к таблице (GOOGLE_SA_JSON). Добавьте ключ в настройках сервера (Render)."}
    try:
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build
    except Exception as e:
        return {"error": "На сервере не установлены Google-библиотеки: %s" % e}
    try:
        info = json.loads(sa_raw)
        creds = Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        sh = build("sheets", "v4", credentials=creds, cache_discovery=False)
        sid = CFG.get("RENT_SHEET_ID", "")
        def g(rng):
            return sh.spreadsheets().values().get(
                spreadsheetId=sid, range=rng,
                valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
        D = {}
        D["cars"] = _rent_rows(g("'Машины'!A3:K40"),
            ["id","model","year","plate","color","price","deposit","cost","status","bought","note"], 11, [0])
        D["rentals"] = _rent_rows(g("'Аренды'!A3:O230"),
            ["id","carid","model","renter","phone","start","end","days","price","sum","deposit","got","debt","status","note"], 15, [0])
        D["expenses"] = _rent_rows(g("'Расходы'!A3:G300"),
            ["date","carid","model","cat","desc","sum","note"], 7, [3,5])
        D["handed"] = _rent_rows(g("'Сдано'!A3:C120"), ["date","sum","comment"], 3, [1])
        D["salary"] = _rent_rows(g("'Зарплата'!A3:C30"), ["date","sum","comment"], 3, [1])
        D["undercollect"] = _rent_rows(g("'Недосбор'!A3:C30"), ["date","sum","comment"], 3, [1])
        months_all = _rent_rows(g("'Отчёт по месяцам'!A3:K20"),
            ["month","start","end","count","days","revenue","debts","expenses","profit","margin","avg"], 11, [0])
        # строку ИТОГО из списка месяцев убираем (итог показываем отдельно в сводке)
        D["months"] = [m for m in months_all if (m.get("month") or "").upper() != "ИТОГО"]
        # Сводка — берём прямо из вашего «Дашборда» (как в таблице), плюс выбранный период.
        dash = g("'Дашборд'!A1:P20")
        def cell(rr, ci):
            row = dash[rr-1] if rr-1 < len(dash) else []
            return _rent_clean(row[ci]) if ci < len(row) else ""
        D["summary"] = {
            "profit": cell(5,1), "revenue": cell(5,5), "debts": cell(5,9), "expenses": cell(5,13),
            "handed": cell(7,1), "balance": cell(7,5), "salary": cell(7,9), "undercollect": cell(7,13),
            "cars_total": cell(11,5), "cars_free": cell(12,5), "cars_rented": cell(13,5), "cars_repair": cell(14,5),
            "rev_accrued": cell(11,13), "avg_check": cell(12,13), "avg_days": cell(13,13), "margin": cell(14,13),
            "rentals_total": cell(17,5), "rentals_active": cell(18,5),
            "plan": cell(8,1), "period": cell(3,5) or "ИТОГО",
        }
        D["synced"] = time.strftime("%d.%m.%Y %H:%M")
        return D
    except Exception as e:
        return {"error": "Не удалось прочитать таблицу: %s" % e}

def rent_data():
    """Кэш на 5 минут; ошибки не кэшируем, чтобы быстро подхватить починку."""
    now = time.time()
    c = _cache.get("rent_data")
    if c and now - c[0] < 300 and not c[1].get("error"):
        return c[1]
    val = rent_fetch()
    if not val.get("error"):
        _cache["rent_data"] = (now, val)
    return val

# ====== АВТО РЕНТ: собственная база (Supabase KV) — ввод учёта прямо на сайте ======
# Данные хранятся одним документом в kv_cache (ключ rent_<company>). Таблица Google
# больше не нужна — сайт самостоятельная система. Импорт из таблицы — разовый (seed).
def _rent_branch():
    """Какой прокат открыт: "" — основной, "2" — второй кабинет (своя база, те же функции)."""
    b = str(getattr(_REQ, "rent_branch", "") or "").strip()
    return b if b in RENT_BRANCHES else ""

def _rent_key(company=None):
    # ключ данных аренды зависит от КОМПАНИИ вошедшего пользователя (мульти-тенант):
    # у Бизмарта rent_bizmart, у демо-клиента rent_<его компания> — данные не пересекаются.
    # Второй прокат того же владельца живёт в соседнем ключе rent_<компания>_2.
    br = _rent_branch()
    return "rent_" + (company or COMPANY_ID) + ("_" + br if br else "")
RENT_DEPOSIT = 3000          # залог по умолчанию за завершённую аренду, сом
RENT_BRANCHES = {"2"}        # какие вторые кабинеты проката разрешены
RENT_MONTHS_RU = ["", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
                  "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"]
RENT_WEEKDAYS_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

def _rnum(s):
    if isinstance(s, (int, float)):
        return int(s)
    s = str(s or "")
    neg = "-" in s
    d = "".join(ch for ch in s if ch.isdigit())
    n = int(d) if d else 0
    return -n if neg else n

def _rdate(s):
    s = (str(s or "")).strip()
    if not s:
        return None
    import datetime
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except Exception:
            pass
    return None

def _rmoney(n):
    return "{:,}".format(int(n)).replace(",", " ")

# кэш документа аренды в памяти: убирает поход в Supabase на каждый запрос/действие.
# Запись (rent_save) обновляет кэш сразу, поэтому правки видны мгновенно; TTL — на случай
# внешних изменений базы.
_RENT_DOC_CACHE = {}
_RENT_DOC_TTL = 60

def rent_doc(company=None):
    key = _rent_key(company)
    ent = _RENT_DOC_CACHE.get(key)
    if ent and (time.time() - ent[0]) < _RENT_DOC_TTL:
        return ent[1]
    d = kv_load(key)
    if not isinstance(d, dict):
        d = {}
    for k in ("cars", "rentals", "expenses", "handed", "salary", "undercollect", "notes", "rtasks"):
        if not isinstance(d.get(k), list):
            d[k] = []
    d.setdefault("seq", 0)
    _RENT_DOC_CACHE[key] = (time.time(), d)
    return d

def _rent_persist_bg(key, snapshot):
    """Фоновое сохранение в Supabase с повторами — чтобы ответ пользователю был мгновенным,
    но запись не терялась при разовом сбое сети."""
    def go():
        for attempt in range(4):
            try:
                _supa("POST", "kv_cache", "?on_conflict=k", {"k": key, "v": snapshot})
                return
            except Exception:
                time.sleep(0.6 * (attempt + 1))
        print("[rent] WARN: не удалось сохранить %s в Supabase после повторов" % key)
    threading.Thread(target=go, daemon=True).start()

def rent_save(d, company=None):
    key = _rent_key(company)
    _RENT_DOC_CACHE[key] = (time.time(), d)   # свежий снимок в кэш — чтение сразу видит правку
    _rent_build_bust(company)                 # готовые ответы устарели — пересоберём при первом чтении
    # сохранение в Supabase — в фоне (сериализация тоже на фоновом потоке, вне критического пути)
    if supa_on():
        _rent_persist_bg(key, d)
    else:
        kv_save(key, d)

def _rent_newid(d, pref):
    d["seq"] = int(d.get("seq", 0)) + 1
    return "%s%03d" % (pref, d["seq"])

# кэш готового ответа по (компания, период): повторное чтение и смена периода — мгновенно.
# Сбрасывается при любой записи (rent_save) и по TTL (просрочка зависит от текущей даты).
_RENT_BUILD_CACHE = {}
_RENT_BUILD_TTL = 120

def _rent_build_bust(company=None):
    pref = _rent_key(company) + "|"
    for k in [k for k in _RENT_BUILD_CACHE if k.startswith(pref)]:
        _RENT_BUILD_CACHE.pop(k, None)

# Тип записи «Сдано»: "" — сдано руководителю (по умолчанию), "salary" — зарплата.
# Записи-зарплаты лежат в том же списке handed, но считаются в «Зарплату», а не в «Сдано».
def _handed_kind(v):
    s = str(v or "").strip().lower()
    return "salary" if (s == "salary" or s.startswith("зарп") or s in ("зп", "з/п")) else ""

def _rent_day_list(r):
    """Сутки аренды по датам: сутки № i начинаются в день start+i, день сдачи не считается.
    30.10–07.12 → 30 и 31 октября, весь ноябрь, 1–6 декабря. Без длительности (или при явной
    опечатке в датах, больше двух лет) — один день начала. Нет даты начала → пусто."""
    import datetime
    sd = _rdate(r.get("start"))
    if not sd:
        return []
    total = int(r.get("_days") or 0)
    if total <= 0 or total > 730:
        return [sd]
    return [sd + datetime.timedelta(days=i) for i in range(total)]

def rent_build(period=None, company=None):
    """Грузит документ из базы, считает производные поля (дни/сумма/долг) и сводку
    за выбранный период (period='YYYY-MM' или None/'ИТОГО'). Списки — новые сверху."""
    ckey = _rent_key(company) + "|" + str(period or "")
    ent = _RENT_BUILD_CACHE.get(ckey)
    if ent and (time.time() - ent[0]) < _RENT_BUILD_TTL:
        return ent[1]
    d = rent_doc(company)
    cars = d["cars"]
    # ── Связь «Машины ↔ Аренды» ──────────────────────────────────────────────
    # «Живой» статус машины считается по арендам, а не хранится вручную:
    #   • есть открытая аренда на эту модель (статус НЕ «Завершена») → «В аренде»
    #   • нет открытых аренд → «Свободна»
    # Как только аренду отмечают «Завершена» — машина сразу снова «Свободна».
    # Ручные статусы «На ремонте» и «Продана» приоритетнее (аренды их не трогают).
    _active_models = set()
    for _r in d["rentals"]:
        _st = str(_r.get("status") or "").lower()
        if _st and "заверш" not in _st:
            _md = (_r.get("model") or "").strip().lower()
            if _md:
                _active_models.add(_md)
    for _c in cars:
        _man = (_c.get("status") or "").strip()
        _manl = _man.lower()
        if "продан" in _manl or "ремонт" in _manl:
            _c["status_live"] = _man               # ручной статус сохраняем
        elif (_c.get("model") or "").strip().lower() in _active_models:
            _c["status_live"] = "В аренде"
        else:
            _c["status_live"] = "Свободна"
    import datetime
    _lt = time.localtime()
    today = datetime.date(_lt.tm_year, _lt.tm_mon, _lt.tm_mday)
    rentals = []
    for r in d["rentals"]:
        x = dict(r)
        sd, ed = _rdate(x.get("start")), _rdate(x.get("end"))
        days = (ed - sd).days if (sd and ed and ed >= sd) else _rnum(x.get("days"))
        price = _rnum(x.get("price"))
        got = _rnum(x.get("got"))
        summ = days * price if (days and price) else _rnum(x.get("sum"))
        # просрочка: активная аренда, дата сдачи прошла → автодолг = дни просрочки × цена
        active = "заверш" not in (str(x.get("status") or "").lower())
        odays = (today - ed).days if (active and ed and ed < today) else 0
        overdue = odays * price if (odays > 0 and price) else 0
        x["_days"] = days
        x["_sum"] = summ
        x["_got"] = got
        x["_overdue_days"] = odays
        x["_overdue"] = overdue
        x["_debt"] = max(summ - got, 0) + overdue
        # ── ДЕПОЗИТ ───────────────────────────────────────────────────────────
        # Когда аренда завершена, за клиентом числится залог. Сумма по умолчанию
        # RENT_DEPOSIT (3000), её можно поменять вручную; галочка «вернули» снимает долг.
        done = not active
        if str(x.get("dep")) not in ("", "None"):
            dep = _rnum(x.get("dep"))                       # сумму задали вручную
        else:
            dep = RENT_DEPOSIT if done else 0               # у всех завершённых — залог по умолчанию
        x["_dep"] = dep
        x["_dep_back"] = bool(x.get("dep_back"))
        x["_dep_hold"] = 0 if (x["_dep_back"] or not done) else dep   # сколько ещё на руках
        x["_dlist"] = _rent_day_list(x)
        rentals.append(x)
    ts = lambda r: r.get("ts", 0)
    rentals.sort(key=ts, reverse=True)
    exps = sorted(d["expenses"], key=ts, reverse=True)
    handed = sorted(d["handed"], key=ts, reverse=True)
    salary = sorted(d["salary"], key=ts, reverse=True)
    under = sorted(d["undercollect"], key=ts, reverse=True)
    # помесячно (по всем данным) — для разбивки и списка периодов
    months = {}
    for r in rentals:
        # деньги аренды делятся по месяцам пропорционально суткам (как и в сводке за период)
        by_month = {}
        for day in r["_dlist"]:
            k = "%04d-%02d" % (day.year, day.month)
            by_month[k] = by_month.get(k, 0) + 1
        for k, n in by_month.items():
            m = months.setdefault(k, {"count": 0, "revenue": 0, "expenses": 0})
            m["count"] += 1
            m["revenue"] += r["_got"] * n / len(r["_dlist"])
    for e in exps:
        ed = _rdate(e.get("date"))
        if not ed:
            continue
        k = "%04d-%02d" % (ed.year, ed.month)
        m = months.setdefault(k, {"count": 0, "revenue": 0, "expenses": 0})
        m["expenses"] += _rnum(e.get("sum"))
    months_list = []
    for k in sorted(months.keys(), reverse=True):
        m = months[k]
        y, mo = k.split("-")
        rev, exx = m["revenue"], m["expenses"]
        months_list.append({"month": "%s %s" % (RENT_MONTHS_RU[int(mo)], y), "count": str(m["count"]),
                            "revenue": _rmoney(rev), "expenses": _rmoney(exx), "profit": _rmoney(rev - exx),
                            "margin": (str(round((rev - exx) / rev * 100)) + "%") if rev else "—"})
    # варианты периода для выбора на дашборде
    periods = [{"key": "ИТОГО", "label": "ИТОГО"}]
    for k in sorted(months.keys(), reverse=True):
        y, mo = k.split("-")
        periods.append({"key": k, "label": "%s %s" % (RENT_MONTHS_RU[int(mo)], y)})
    # фильтр по выбранному периоду:
    #   None / 'ИТОГО'           — всё
    #   'YYYY-MM'                — месяц
    #   'YYYY-MM-DD:YYYY-MM-DD'  — произвольный диапазон (день/неделя/период)
    sel = period if (period and period != "ИТОГО") else None
    rng = None
    if sel and ":" in sel:
        a, _, b = sel.partition(":")
        rng = (_rdate(a.strip()), _rdate(b.strip()))
        if rng[0] and rng[1] and rng[1] < rng[0]:
            rng = (rng[1], rng[0])
    def inper(datestr):
        if not sel:
            return True
        dt = _rdate(datestr)
        if not dt:
            return False
        if rng:
            lo, hi = rng
            return bool((not lo or dt >= lo) and (not hi or dt <= hi))
        return ("%04d-%02d" % (dt.year, dt.month)) == sel
    # ── аренда делится ПО ДНЯМ ──────────────────────────────────────────────
    # Решение владельца 23.12.2026 (вместо учёта целиком по дате начала с 01.10.2026):
    # машина уехала 30.10 и вернулась 07.12 → 30–31 октября идут в октябрь, ноябрь в ноябрь,
    # 1–6 декабря в декабрь. Периоду засчитывается доля денег = его сутки / все сутки аренды.
    def _day_in(day):
        if rng:
            return bool((not rng[0] or day >= rng[0]) and (not rng[1] or day <= rng[1]))
        return ("%04d-%02d" % (day.year, day.month)) == sel
    frent = []
    for r in rentals:
        x = dict(r)
        if not sel:
            x["_k"], x["_days_in"] = 1.0, int(r.get("_days") or 0)
        else:
            inside = [day for day in r["_dlist"] if _day_in(day)]
            if not inside:
                continue
            x["_k"] = len(inside) / len(r["_dlist"])
            x["_days_in"] = len(inside) if int(r.get("_days") or 0) > 0 else 0
        frent.append(x)
    fstart = [r for r in frent if inper(r.get("start"))]   # начались внутри периода
    fexp = [e for e in exps if inper(e.get("date"))]
    fhanded_all = [h for h in handed if inper(h.get("date"))]
    fhanded = [h for h in fhanded_all if _handed_kind(h.get("kind")) != "salary"]
    fsalary = [s for s in salary if inper(s.get("date"))] + \
              [h for h in fhanded_all if _handed_kind(h.get("kind")) == "salary"]
    funder = [u for u in under if inper(u.get("date"))]
    # суммы за выбранный период (доля аренды, прошедшая внутри него)
    revenue = sum(r["_got"] * r["_k"] for r in frent)
    accrued = sum(r["_sum"] * r["_k"] for r in frent)
    debts = sum(r["_debt"] * r["_k"] for r in frent)
    exp_sum = sum(_rnum(e.get("sum")) for e in fexp)
    handed_sum = sum(_rnum(h.get("sum")) for h in fhanded)
    salary_sum = sum(_rnum(s.get("sum")) for s in fsalary)
    under_sum = sum(_rnum(u.get("sum")) for u in funder)
    profit = revenue - exp_sum
    balance = profit - handed_sum - salary_sum - under_sum
    cnt = len(frent)
    dl = [int(r["_days"]) for r in frent if int(r.get("_days") or 0) > 0]   # длина аренды целиком
    avg_days = round(sum(dl) / len(dl), 1) if dl else 0
    scnt = lambda w: sum(1 for c in cars if w in (c.get("status_live") or c.get("status") or "").lower())
    active = sum(1 for r in frent if "заверш" not in (r.get("status") or "").lower() and (r.get("status") or ""))
    if rng:
        _fl = lambda dt: dt.strftime("%d.%m.%Y") if dt else "…"
        per_label = "%s — %s" % (_fl(rng[0]), _fl(rng[1])) if rng[0] != rng[1] else _fl(rng[0])
    else:
        per_label = next((p["label"] for p in periods if p["key"] == (sel or "ИТОГО")), "ИТОГО")
    # анализ по машинам (за выбранный период): какая машина сколько заработала
    exp_by_model = {}
    for e in fexp:
        md = (e.get("model") or "").strip()
        if md:
            exp_by_model[md] = exp_by_model.get(md, 0) + _rnum(e.get("sum"))
    car_an = []
    for c in cars:
        if "продан" in (c.get("status") or "").lower():   # проданные — в архиве, не в анализе
            continue
        md = (c.get("model") or "").strip()
        cr = [r for r in frent if (r.get("model") or "").strip() == md]
        crev = sum(r["_got"] * r["_k"] for r in cr)
        cdebt = sum(r["_debt"] * r["_k"] for r in cr)
        cdays = sum(r["_days_in"] for r in cr if r["_days_in"] > 0)
        cexp = exp_by_model.get(md, 0)
        cprof = crev - cexp
        ccost = _rnum(c.get("cost"))
        car_an.append({"id": c.get("id", ""), "model": md, "count": str(len(cr)), "days": str(cdays),
                       "revenue": _rmoney(crev), "debts": _rmoney(cdebt), "expenses": _rmoney(cexp),
                       "profit": _rmoney(cprof), "margin": (str(round(cprof / crev * 100)) + "%") if crev else "—",
                       "cost": _rmoney(ccost) if ccost else "", "payback": (str(round(crev / ccost * 100)) + "%") if ccost else "—",
                       "_profit": cprof, "_rev": crev})
    car_an.sort(key=lambda x: x["_profit"], reverse=True)
    # ABC-анализ парка по выручке (A ≤80%, B ≤95%, C — остальное)
    abc = []
    tot_rev_cars = sum(x["_rev"] for x in car_an) or 0
    cum = 0
    for c in sorted(car_an, key=lambda x: x["_rev"], reverse=True):
        if c["_rev"] <= 0:
            continue
        share = c["_rev"] / tot_rev_cars * 100 if tot_rev_cars else 0
        cum += share
        cls = "A" if cum <= 80 else ("B" if cum <= 95 else "C")
        abc.append({"model": c["model"], "revenue": c["revenue"], "share": str(round(share)) + "%",
                    "cum": str(round(cum)) + "%", "cls": cls})
    # выручка по дням недели (по дате старта аренды, за период)
    # берём только аренды, стартовавшие внутри периода — иначе заехавшая из прошлого
    # месяца попала бы в статистику чужого дня
    wd = [{"d": RENT_WEEKDAYS_RU[i], "revenue": 0, "count": 0} for i in range(7)]
    for r in fstart:
        sd = _rdate(r.get("start"))
        if sd:
            wd[sd.weekday()]["revenue"] += r["_got"]
            wd[sd.weekday()]["count"] += 1
    wd_max = max([x["revenue"] for x in wd]) if wd else 0
    weekdays = [{"d": x["d"], "count": str(x["count"]), "revenue": _rmoney(x["revenue"]),
                 "pct": (round(x["revenue"] / wd_max * 100) if wd_max else 0)} for x in wd]
    best_wd = max(wd, key=lambda x: x["revenue"])["d"] if wd_max else "—"
    # выручка по дням (диаграмма): каждый день получает свою долю — в сумме выручка периода
    dd_map = {}
    for r in frent:
        for day in r["_dlist"]:
            if sel and not _day_in(day):
                continue
            kk = "%04d-%02d-%02d" % (day.year, day.month, day.day)
            dd_map[kk] = dd_map.get(kk, 0) + r["_got"] / len(r["_dlist"])
    dd_max = max(dd_map.values()) if dd_map else 0
    daily = []
    for kk in sorted(dd_map.keys()):
        y, mo, da = kk.split("-")
        daily.append({"day": da, "date": "%s.%s" % (da, mo), "revenue": dd_map[kk],
                      "revenue_f": _rmoney(dd_map[kk]), "pct": (round(dd_map[kk] / dd_max * 100) if dd_max else 0)})
    # КЛИЕНТЫ (арендаторы) — агрегат из аренд за период: кто, телефон, сколько раз, выручка, долг, последняя
    cl_map = {}
    for r in frent:
        nm = (r.get("renter") or "").strip()
        ph = (r.get("phone") or "").strip()
        if not nm and not ph:
            continue
        key = (nm.lower() + "|" + ph)
        c = cl_map.get(key)
        if not c:
            c = {"name": nm, "phone": ph, "count": 0, "rev": 0, "debt": 0, "last": "", "_ord": None, "cars": set()}
            cl_map[key] = c
        c["count"] += 1
        c["rev"] += r["_got"] * r["_k"]
        c["debt"] += r["_debt"] * r["_k"]
        if r.get("model"):
            c["cars"].add(r.get("model"))
        sd = _rdate(r.get("start"))
        if sd and (c["_ord"] is None or sd > c["_ord"]):
            c["_ord"] = sd
            c["last"] = r.get("start", "")
    clients = [{"name": c["name"] or "—", "phone": c["phone"], "count": str(c["count"]),
                "revenue": _rmoney(c["rev"]), "debt": _rmoney(c["debt"]), "_debt": c["debt"],
                "last": c["last"], "cars": ", ".join(sorted(c["cars"]))}
               for c in sorted(cl_map.values(), key=lambda x: x["rev"], reverse=True)]
    # ── ДЕПОЗИТЫ: кто сколько оставил, что ещё не вернули ────────────────────
    # Залог не делится по дням: он один на аренду и числится за месяцем её начала.
    dep_map = {}
    for r in fstart:
        if not r.get("_dep"):
            continue
        nm = (r.get("renter") or "").strip()
        ph = (r.get("phone") or "").strip()
        if not nm and not ph:
            nm = "—"
        key = (nm.lower() + "|" + ph)
        c = dep_map.setdefault(key, {"name": nm, "phone": ph, "count": 0, "sum": 0,
                                     "hold": 0, "back": 0, "cars": set(), "last": ""})
        c["count"] += 1
        c["sum"] += r["_dep"]
        c["hold"] += r["_dep_hold"]
        c["back"] += (r["_dep"] - r["_dep_hold"])
        if r.get("model"):
            c["cars"].add(r["model"])
        if r.get("end"):
            c["last"] = r["end"]
    deposits = [{"name": c["name"] or "—", "phone": c["phone"], "count": str(c["count"]),
                 "sum": _rmoney(c["sum"]), "hold": _rmoney(c["hold"]) if c["hold"] else "",
                 "back": _rmoney(c["back"]) if c["back"] else "", "_hold": c["hold"],
                 "last": c["last"], "cars": ", ".join(sorted(c["cars"]))}
                for c in sorted(dep_map.values(), key=lambda x: (-x["hold"], -x["sum"]))]
    dep_hold_sum = sum(r["_dep_hold"] for r in fstart)
    dep_total_sum = sum(r["_dep"] for r in fstart)

    # план выручки: цель на месяц и % выполнения по каждому месяцу (по всем данным)
    plan_target = _rnum(d.get("plan_target")) or 400000
    plan_rows = []
    plan_fact_tot = 0
    for k in sorted(months.keys()):
        m = months[k]
        y, mo = k.split("-")
        fact = m["revenue"]
        plan_fact_tot += fact
        plan_rows.append({"month": "%s %s" % (RENT_MONTHS_RU[int(mo)], y), "plan": _rmoney(plan_target),
                          "fact": _rmoney(fact), "pct": (str(round(fact / plan_target * 100)) + "%") if plan_target else "—",
                          "pct_num": round(fact / plan_target * 100) if plan_target else 0})
    plan_block = {"target": _rmoney(plan_target), "target_raw": plan_target, "rows": plan_rows,
                  "total_plan": _rmoney(plan_target * len(plan_rows)), "total_fact": _rmoney(plan_fact_tot),
                  "total_pct": (str(round(plan_fact_tot / (plan_target * len(plan_rows)) * 100)) + "%") if (plan_target and plan_rows) else "—"}
    summary = {
        "profit": _rmoney(profit), "revenue": _rmoney(revenue), "debts": _rmoney(debts), "expenses": _rmoney(exp_sum),
        "handed": _rmoney(handed_sum), "balance": _rmoney(balance), "salary": _rmoney(salary_sum), "undercollect": _rmoney(under_sum),
        "dep_hold": _rmoney(dep_hold_sum), "dep_total": _rmoney(dep_total_sum), "dep_default": _rmoney(RENT_DEPOSIT),
        "cars_total": str(sum(1 for c in cars if "продан" not in (c.get("status") or "").lower())),
        "cars_free": str(scnt("свобод")), "cars_rented": str(scnt("аренд")), "cars_repair": str(scnt("ремонт")),
        "rev_accrued": _rmoney(accrued), "avg_check": _rmoney(round(sum(r["_sum"] for r in frent) / cnt) if cnt else 0),
        "avg_days": str(avg_days).replace(".", ","), "margin": (str(round(profit / revenue * 100)) + "%") if revenue else "—",
        "rentals_total": str(cnt), "rentals_active": str(active), "plan": "", "period": per_label,
        "period_key": (sel or "ИТОГО"),
        "commission_pct": (int(float(d.get("commission_pct"))) if d.get("commission_pct") not in (None, "") else 10),
        "commissions": d.get("commissions") or {},
        "currency": (d.get("currency") or "сом"),
        "som_per_usd": (float(d.get("som_per_usd")) if d.get("som_per_usd") not in (None, "") else 87.0),
    }
    # форматируем для показа (а raw — для редактирования формой)
    def fr(r):
        return {"id": r.get("id", ""), "model": r.get("model", ""), "renter": r.get("renter", ""),
                "phone": r.get("phone", ""), "start": r.get("start", ""), "end": r.get("end", ""),
                "return_time": r.get("return_time", ""),
                "days": str(r["_days"] or ""), "price": _rmoney(_rnum(r.get("price"))) if _rnum(r.get("price")) else "",
                "sum": _rmoney(r["_sum"]), "got": _rmoney(r["_got"]) if r.get("got") not in (None, "") else "",
                "debt": _rmoney(r["_debt"]), "status": r.get("status", ""), "note": r.get("note", ""),
                "overdue": _rmoney(r["_overdue"]) if r["_overdue"] else "", "overdue_days": r["_overdue_days"],
                "by": r.get("by", ""), "edit_by": r.get("edit_by", ""),
                "price_raw": _rnum(r.get("price")), "got_raw": _rnum(r.get("got")),
                "dep": _rmoney(r["_dep"]) if r["_dep"] else "", "dep_raw": r["_dep"],
                "dep_back": r["_dep_back"], "dep_hold": _rmoney(r["_dep_hold"]) if r["_dep_hold"] else ""}
    def fe(e):
        return {"id": e.get("id", ""), "date": e.get("date", ""), "model": e.get("model", ""),
                "cat": e.get("cat", ""), "desc": e.get("desc", ""), "sum": _rmoney(_rnum(e.get("sum"))),
                "by": e.get("by", ""), "edit_by": e.get("edit_by", ""), "sum_raw": _rnum(e.get("sum"))}
    def fh(h):
        return {"id": h.get("id", ""), "date": h.get("date", ""), "sum": _rmoney(_rnum(h.get("sum"))),
                "comment": h.get("comment", ""), "by": h.get("by", ""), "sum_raw": _rnum(h.get("sum")),
                "kind": _handed_kind(h.get("kind"))}
    result = {"data": {"cars": cars, "rentals": [fr(r) for r in rentals], "expenses": [fe(e) for e in exps],
                     "handed": [fh(h) for h in handed], "salary": [fh(s) for s in salary],
                     "undercollect": [fh(u) for u in under], "months": months_list,
                     "caranalysis": car_an, "plan": plan_block,
                     "abc": abc, "weekdays": weekdays, "best_weekday": best_wd, "daily": daily,
                     "clients": clients, "deposits": deposits,
                     "audit": sorted(d.get("audit", []), key=lambda x: x.get("ts", 0), reverse=True)[:400],
                     "notes": sorted(d.get("notes", []), key=lambda x: x.get("ts", 0), reverse=True),
                     "rtasks": sorted(d.get("rtasks", []), key=lambda x: (x.get("status") == "done", -x.get("ts", 0))),
                     "staff": [{"login": (v.get("login") or "").lower(), "name": (v.get("name") or v.get("login") or ""),
                                "role": (v.get("role") or "")}
                               for v in company_users(company or COMPANY_ID) if not v.get("owner")]},
            "summary": summary, "periods": periods, "synced": time.strftime("%d.%m.%Y %H:%M")}
    _RENT_BUILD_CACHE[ckey] = (time.time(), result)
    _rent_build_trim()
    return result

_RENT_BUILD_KEEP = 8   # готовых ответов в памяти не больше N (каждый ~2–3 МБ объектов Python);
                       # у владельца обычно 4–5 ключей (два проката, «ИТОГО», выбранный месяц)

def _rent_build_trim():
    """Раньше ответы за каждый открытый месяц (и обоих прокатов) лежали в памяти до перезапуска:
    протухший элемент заменялся только при повторном запросе того же месяца. Выметаем протухшее
    и держим не больше _RENT_BUILD_KEEP самых свежих."""
    try:
        now = time.time()
        for k, (t, _v) in list(_RENT_BUILD_CACHE.items()):
            if now - t >= _RENT_BUILD_TTL:
                _RENT_BUILD_CACHE.pop(k, None)
        while len(_RENT_BUILD_CACHE) > _RENT_BUILD_KEEP:
            _RENT_BUILD_CACHE.pop(min(_RENT_BUILD_CACHE.items(), key=lambda kv: kv[1][0])[0], None)
    except Exception:
        pass

def _rent_diff(before, after, fields):
    """Список изменённых полей [{f, old, new}] между старой и новой записью — для журнала."""
    out = []
    for f in fields:
        a = before.get(f, ""); b = after.get(f, "")
        if str(a) != str(b):
            out.append({"f": f, "old": a, "new": b})
    return out

def _rent_log(d, action, tp, rec_id, label, changes, who, now_ms):
    """Пишет запись в журнал изменений d['audit'] (храним последние 1500)."""
    if not changes:
        return
    log = d.setdefault("audit", [])
    log.append({"ts": now_ms, "by": who or "", "action": action, "type": tp,
                "id": rec_id, "label": label or "", "changes": changes})
    if len(log) > 1500:
        del log[:len(log) - 1500]

def _rent_log_add(d, tp, rec, fields, label, who, now_ms):
    """Записывает в журнал создание записи (пустое → значение)."""
    ch = [{"f": f, "old": "", "new": rec.get(f, "")} for f in fields if str(rec.get(f, "")) != ""]
    _rent_log(d, "add", tp, rec.get("id"), label, ch, who, now_ms)

def rent_apply(action, p, company=None, user=None):
    """Изменение данных аренды. Возвращает свежий rent_build().
    Автор записи фиксируется в поле `by`. Машины и план правит только владелец.
    Аренды сотрудник правит и удаляет без ограничений по полям — контроль идёт через журнал
    d['audit'] (создание/правка/удаление, было → стало), который владелец видит во вкладке
    «История изменений». Телефон арендатора обязателен при заведении аренды."""
    d = rent_doc(company)
    user = user or {}
    is_owner = bool(user.get("owner")) or ("all" in (user.get("sections") or []))
    who = user.get("name") or user.get("login") or ""
    now_ms = int(time.time() * 1000)
    # Заметки и задачи: владелец ИЛИ администратор (роль содержит «админ»).
    # (доп. совместимость: старый токен rent_notes_edit в sections тоже даёт право)
    role_l = (user.get("role") or "").lower()
    is_admin = is_owner or ("админ" in role_l) or ("admin" in role_l) or ("rent_notes_edit" in (user.get("sections") or []))
    if action in ("add_note", "edit_note", "del_note",
                  "add_rtask", "edit_rtask", "del_rtask") and not is_admin:
        return {"error": "Заметки и задачи может ставить и менять владелец или администратор"}
    # Машины: владелец ИЛИ сотрудник с полным доступом «rent_cars_full»
    can_cars = is_owner or ("rent_cars_full" in (user.get("sections") or []))
    if action in ("add_car", "edit_car", "del_car") and not can_cars:
        return {"error": "Машины может менять владелец или сотрудник с доступом «Машины: полный»"}
    # План и оплата — только владелец
    if action in ("set_plan", "set_commission", "set_currency", "set_fx", "set_oil_interval") and not is_owner:
        return {"error": "План и оплату может менять только владелец"}
    def keep(lst, _id):
        return [x for x in lst if x.get("id") != _id]
    def find(lst, _id):
        for x in lst:
            if x.get("id") == _id:
                return x
        return None
    def stamp_new(rec):
        rec["by"] = who; rec["by_ts"] = now_ms
        return rec
    def stamp_edit(rec):
        if rec is not None:
            rec["edit_by"] = who; rec["edit_ts"] = now_ms
        return rec
    if action == "add_rental":
        # Телефон арендатора обязателен при заведении новой аренды (по требованию владельца)
        if not str(p.get("phone") or "").strip():
            return {"error": "Укажите номер телефона арендатора — без него аренду завести нельзя."}
        _nr = stamp_new({"id": _rent_newid(d, "RN"), "ts": now_ms,
            "model": p.get("model", ""), "renter": p.get("renter", ""), "phone": p.get("phone", ""),
            "start": p.get("start", ""), "end": p.get("end", ""), "return_time": p.get("return_time", ""),
            "price": p.get("price", ""),
            "got": p.get("got", ""), "status": (p.get("status") or "Активна"), "note": p.get("note", "")})
        d["rentals"].append(_nr)
        _rent_log_add(d, "аренда", _nr, ("model", "renter", "phone", "start", "end", "price", "got", "status"),
                      ((_nr.get("model") or "") + (" · " + _nr.get("renter") if _nr.get("renter") else "")),
                      who, now_ms)
    elif action == "edit_rental":
        r = find(d["rentals"], p.get("id"))
        if r:
            # Полей-запретов нет: сотрудник правит аренду целиком. Контроль — журнал
            # изменений ниже (вкладка «История изменений» у владельца: было → стало).
            _before = dict(r)
            for f in ("model", "renter", "phone", "start", "end", "return_time", "price", "got", "status", "note", "dep", "dep_back"):
                if f in p:
                    r[f] = p[f]
            stamp_edit(r)
            _rent_log(d, "edit", "аренда", r.get("id"),
                      ((r.get("model") or "") + (" · " + r.get("renter") if r.get("renter") else "")),
                      _rent_diff(_before, r, ("model", "renter", "phone", "start", "end", "return_time", "price", "got", "status", "note", "dep", "dep_back")),
                      who, now_ms)
    elif action == "set_dep":
        # Галочка «залог вернули» и правка суммы залога прямо из таблицы аренд.
        r = find(d["rentals"], p.get("id"))
        if r:
            _before = dict(r)
            if "dep" in p:
                r["dep"] = p.get("dep")
            if "dep_back" in p:
                r["dep_back"] = bool(p.get("dep_back"))
            stamp_edit(r)
            _rent_log(d, "edit", "залог", r.get("id"),
                      ((r.get("model") or "") + (" · " + r.get("renter") if r.get("renter") else "")),
                      _rent_diff(_before, r, ("dep", "dep_back")), who, now_ms)
    elif action == "del_rental":
        _dr = find(d["rentals"], p.get("id"))
        if _dr:
            _rent_log(d, "del", "аренда", _dr.get("id"),
                      ((_dr.get("model") or "") + (" · " + _dr.get("renter") if _dr.get("renter") else "")),
                      [{"f": k, "old": _dr.get(k, ""), "new": ""} for k in ("start", "end", "price", "got", "status")],
                      who, now_ms)
        d["rentals"] = keep(d["rentals"], p.get("id"))
    elif action == "add_expense":
        _ne = stamp_new({"id": _rent_newid(d, "EX"), "ts": now_ms,
            "date": p.get("date", ""), "model": p.get("model", ""), "cat": p.get("cat", ""),
            "desc": p.get("desc", ""), "sum": p.get("sum", "")})
        d["expenses"].append(_ne)
        _rent_log_add(d, "расход", _ne, ("date", "model", "cat", "desc", "sum"),
                      (_ne.get("cat") or _ne.get("desc") or ""), who, now_ms)
    elif action == "edit_expense":
        e = find(d["expenses"], p.get("id"))
        if e:
            _before = dict(e)
            for f in ("date", "model", "cat", "desc", "sum"):
                if f in p:
                    e[f] = p[f]
            stamp_edit(e)
            _rent_log(d, "edit", "расход", e.get("id"), (e.get("cat") or e.get("desc") or ""),
                      _rent_diff(_before, e, ("date", "model", "cat", "desc", "sum")), who, now_ms)
    elif action == "del_expense":
        _de = find(d["expenses"], p.get("id"))
        if _de:
            _rent_log(d, "del", "расход", _de.get("id"), (_de.get("cat") or _de.get("desc") or ""),
                      [{"f": k, "old": _de.get(k, ""), "new": ""} for k in ("date", "cat", "sum")], who, now_ms)
        d["expenses"] = keep(d["expenses"], p.get("id"))
    elif action == "add_handed":
        _nh = stamp_new({"id": _rent_newid(d, "HD"), "ts": now_ms,
            "date": p.get("date", ""), "sum": p.get("sum", ""), "comment": p.get("comment", ""),
            "kind": _handed_kind(p.get("kind"))})
        d["handed"].append(_nh)
        _rent_log_add(d, "сдано", _nh, ("date", "sum", "comment", "kind"), (_nh.get("comment") or ""), who, now_ms)
    elif action == "edit_handed":
        h = find(d["handed"], p.get("id"))
        if h:
            _before = dict(h)
            for f in ("date", "sum", "comment"):
                if f in p:
                    h[f] = p[f]
            if "kind" in p:
                h["kind"] = _handed_kind(p.get("kind"))
            stamp_edit(h)
            _rent_log(d, "edit", "сдано", h.get("id"), (h.get("comment") or ""),
                      _rent_diff(_before, h, ("date", "sum", "comment", "kind")), who, now_ms)
    elif action == "del_handed":
        _dh = find(d["handed"], p.get("id"))
        if _dh:
            _rent_log(d, "del", "сдано", _dh.get("id"), (_dh.get("comment") or ""),
                      [{"f": k, "old": _dh.get(k, ""), "new": ""} for k in ("date", "sum")], who, now_ms)
        d["handed"] = keep(d["handed"], p.get("id"))
    elif action == "add_car":
        d["cars"].append(stamp_new({"id": _rent_newid(d, "M"), "ts": now_ms,
            "model": p.get("model", ""), "plate": p.get("plate", ""), "price": p.get("price", ""),
            "deposit": p.get("deposit", ""), "cost": p.get("cost", ""),
            "sold_price": p.get("sold_price", ""), "sold_date": p.get("sold_date", ""),
            "status": (p.get("status") or "Свободна"), "note": p.get("note", "")}))
    elif action == "edit_car":
        c = find(d["cars"], p.get("id"))
        if c:
            for f in ("model", "plate", "price", "deposit", "cost", "sold_price", "sold_date", "status", "note"):
                if f in p:
                    c[f] = p[f]
            stamp_edit(c)
    elif action == "del_car":
        d["cars"] = keep(d["cars"], p.get("id"))
    elif action == "set_plan":
        d["plan_target"] = _rnum(p.get("plan_target"))
    elif action == "set_currency":
        cur = (str(p.get("currency") or "").strip())[:8] or "сом"
        d["currency"] = cur
    elif action == "set_oil_interval":             # через сколько км менять масло (вкладка GPS)
        iv = _rnum(p.get("km"))
        d["oil_interval"] = int(iv) if iv and 1000 <= iv <= 30000 else 5000
        _TRACK_CACHE.clear()                       # интервал влияет на статусы — пересчитать
    elif action == "set_fx":                       # курс сом за 1$ (для перевода оклада в зарплате)
        fx = _rnum(p.get("som_per_usd"))
        d["som_per_usd"] = fx if fx and fx > 0 else 87
    elif action == "set_commission":
        # общий % по умолчанию + персональные % по логинам
        dp = p.get("default_pct")
        if dp not in (None, ""):
            d["commission_pct"] = _rnum(dp)
        comm = d.get("commissions") or {}
        for lg, pct in (p.get("map") or {}).items():
            comm[str(lg).lower()] = _rnum(pct)
        d["commissions"] = comm
    elif action == "add_note":
        d["notes"].append(stamp_new({"id": _rent_newid(d, "NT"), "ts": now_ms,
            "text": p.get("text", "")}))
    elif action == "edit_note":
        n = find(d["notes"], p.get("id"))
        if n:
            if "text" in p:
                n["text"] = p["text"]
            stamp_edit(n)
    elif action == "del_note":
        d["notes"] = keep(d["notes"], p.get("id"))
    elif action == "add_rtask":
        d["rtasks"].append(stamp_new({"id": _rent_newid(d, "TK"), "ts": now_ms,
            "text": p.get("text", ""), "assignee": (str(p.get("assignee") or "")).lower(),
            "due": p.get("due", ""), "status": "open"}))
    elif action == "edit_rtask":
        t = find(d["rtasks"], p.get("id"))
        if t:
            for f in ("text", "assignee", "due", "status"):
                if f in p:
                    t[f] = (str(p[f]).lower() if f == "assignee" else p[f])
            stamp_edit(t)
    elif action == "del_rtask":
        d["rtasks"] = keep(d["rtasks"], p.get("id"))
    elif action == "done_rtask":
        # отметить выполнение может владелец/администратор ИЛИ исполнитель своей задачи
        t = find(d["rtasks"], p.get("id"))
        if t:
            mylogin = (user.get("login") or "").lower()
            if not is_admin and (t.get("assignee") or "") != mylogin:
                return {"error": "Можно отмечать только свои задачи"}
            t["status"] = "open" if (t.get("status") == "done") else "done"
            t["done_by"] = who; t["done_ts"] = now_ms
    elif action == "import":
        return rent_import(d, p, company, who, now_ms)
    else:
        return {"error": "неизвестное действие"}
    rent_save(d, company)
    return rent_build(None, company)

RENT_IMPORT_FIELDS = {
    "cars": ("M", ["model", "plate", "price", "deposit", "cost", "status", "note"]),
    "rentals": ("RN", ["model", "renter", "phone", "start", "end", "price", "got", "status", "note"]),
    "expenses": ("EX", ["date", "model", "cat", "desc", "sum"]),
    "handed": ("HD", ["date", "sum", "comment"]),
}

def rent_import(d, p, company, who, now_ms):
    """Импорт из Excel/CSV. p={cars:[],rentals:[],expenses:[],handed:[],mode}.
    mode='replace' — заменить раздел целиком; иначе (по умолчанию) — добавить/обновить по id.
    Возвращает {ok, build, report}. Данные не теряются: пустые разделы не трогаем."""
    mode = (p.get("mode") or "merge").lower()
    report = {}
    for sec, (prefix, fields) in RENT_IMPORT_FIELDS.items():
        rows = p.get(sec)
        if not isinstance(rows, list) or not rows:
            continue
        cleaned = []
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            rec = {f: ("" if raw.get(f) is None else str(raw.get(f)).strip()) for f in fields}
            if not any(rec.values()):
                continue
            # Тип «Сдано» (руководителю / зарплата) — только если столбец есть в файле,
            # иначе старый файл без «Типа» при обновлении по id не стирает пометку «Зарплата».
            if sec == "handed" and "kind" in raw:
                rec["kind"] = _handed_kind(raw.get("kind"))
            rec["id"] = (str(raw.get("id")).strip() if raw.get("id") else "") or _rent_newid(d, prefix)
            rec["ts"] = raw.get("ts") or now_ms
            rec["by"] = who
            cleaned.append(rec)
        if not cleaned:
            continue
        if mode == "replace":
            d[sec] = cleaned
            report[sec] = {"added": len(cleaned), "updated": 0, "mode": "replace"}
        else:
            byid = {x.get("id"): x for x in d.get(sec, [])}
            added = updated = 0
            for rec in cleaned:
                if rec["id"] in byid:
                    byid[rec["id"]].update(rec); updated += 1
                else:
                    d.setdefault(sec, []).append(rec); added += 1
            report[sec] = {"added": added, "updated": updated, "mode": "merge"}
    rent_save(d, company)
    return {"ok": True, "report": report, "build": rent_build(None, company)}

def amo_get(path):
    """GET-запрос к amoCRM с токеном. Возвращает dict (или {} если пусто)."""
    url = BASE + path
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + CFG.get("AMO_TOKEN", ""),
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8").strip()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        return {"_error": "HTTP {}".format(e.code)}
    except Exception as e:
        return {"_error": str(e)}

# --- Импорт из amoCRM в CRM Штурвала ---
# сопоставление этапов amoCRM → стадии Штурвала (CRM_STATUSES). Отказ проверяем ДО «закрыто».
AMO_STATUS_MAP = [
    (("неразобр", "новая", "входящ", "первичн"), "Новая заявка"),
    (("обработ", "думает", "связал", "перезвон", "квалифи", "переговор"), "В обработке"),
    (("счет", "счёт", "ожидание оплат", "ожидает оплат", "выставл"), "Ожидает оплаты"),
    (("оплач", "готов к отправ", "предоплат"), "Готов к отправке"),
    (("пути", "отправл", "доставк", "отгруж"), "В пути"),
    (("получил", "успешно", "реализова", "выполн", "завершён"), "Клиент получил товар"),
]

def _amo_map_status(name):
    n = (name or "").lower()
    for kws, st in AMO_STATUS_MAP:
        for kw in kws:
            if kw in n:
                return st
    return "Новая заявка"

def _amo_iso(ts):
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)) if ts else ""
    except Exception:
        return ""

def _amo_contacts_index(max_pages=12):
    """id контакта -> {name, phone} (тянем постранично, по 250)."""
    idx = {}
    for n in range(1, max_pages + 1):
        r = amo_get("/contacts?limit=250&page=%d" % n)
        cs = r.get("_embedded", {}).get("contacts", [])
        if not cs:
            break
        for c in cs:
            phone = ""
            for f in (c.get("custom_fields_values") or []):
                if f.get("field_code") == "PHONE":
                    vals = f.get("values") or []
                    if vals:
                        phone = vals[0].get("value", "")
                    break
            idx[c.get("id")] = {"name": c.get("name") or "", "phone": phone}
        if len(cs) < 250:
            break
    return idx

def amo_import():
    """Выгрузить из amoCRM контакты + сделки и привести к формату CRM Штурвала."""
    pipes = amo_get("/leads/pipelines")
    status_name = {}
    for p in pipes.get("_embedded", {}).get("pipelines", []):
        for s in p.get("_embedded", {}).get("statuses", []):
            status_name[s["id"]] = s["name"]
    contacts = _amo_contacts_index()
    leads = []
    for n in range(1, 13):                       # до 3000 сделок
        r = amo_get("/leads?limit=250&with=contacts&order[created_at]=desc&page=%d" % n)
        ls = r.get("_embedded", {}).get("leads", [])
        if not ls:
            break
        leads.extend(ls)
        if len(ls) < 250:
            break
    clients = {}
    deals = []
    for l in leads:
        cid = None
        for c in (l.get("_embedded", {}).get("contacts") or []):
            cid = c.get("id")
            if c.get("is_main"):
                break
        cinfo = contacts.get(cid, {}) if cid else {}
        cname = cinfo.get("name") or l.get("name") or "Без имени"
        ckey = "amo_c_%s" % (cid if cid else ("lead_%s" % l.get("id")))
        if ckey not in clients:
            clients[ckey] = {"amo_id": ckey, "name": cname,
                             "phone": cinfo.get("phone", ""), "source": "amocrm",
                             "created_at": _amo_iso(l.get("created_at"))}
        deals.append({"amo_id": "amo_l_%s" % l.get("id"), "client_key": ckey,
                      "name": l.get("name") or cname,
                      "status": _amo_map_status(status_name.get(l.get("status_id"))),
                      "amount": l.get("price") or 0,
                      "created_at": _amo_iso(l.get("created_at"))})
    return {"clients": list(clients.values()), "deals": deals,
            "count_clients": len(clients), "count_deals": len(deals),
            "account": CFG.get("AMO_SUBDOMAIN")}

def build_overview():
    # 1) воронки и этапы: status_id -> название
    pipes = amo_get("/leads/pipelines")
    status_name = {}
    pipelines = []
    for p in pipes.get("_embedded", {}).get("pipelines", []):
        stages = []
        for s in p.get("_embedded", {}).get("statuses", []):
            status_name[s["id"]] = s["name"]
            stages.append(s["name"])
        pipelines.append({"name": p["name"], "stages": stages})

    # 2+3) сделки: тянем до 6 страниц (1500 шт) ПАРАЛЛЕЛЬНО — это ~1 запрос по времени вместо 6
    pages = {}
    def _fetch_page(n):
        pages[n] = amo_get("/leads?limit=250&order[created_at]=desc&page={}".format(n))
    ths = [threading.Thread(target=_fetch_page, args=(n,)) for n in range(1, 7)]
    for t in ths: t.start()
    for t in ths: t.join()

    all_leads = []
    for n in range(1, 7):
        all_leads.extend(pages.get(n, {}).get("_embedded", {}).get("leads", []))
    sampled = len(pages.get(6, {}).get("_embedded", {}).get("leads", [])) >= 250

    def summarize(leads):
        by_stage = {}; tc = 0; ts = 0
        for l in leads:
            st = status_name.get(l.get("status_id"), "—"); pr = l.get("price") or 0
            agg = by_stage.setdefault(st, {"count": 0, "sum": 0})
            agg["count"] += 1; agg["sum"] += pr; tc += 1; ts += pr
        stage_summary = [{"stage": k, "count": v["count"], "sum": v["sum"]}
                         for k, v in sorted(by_stage.items(), key=lambda x: -x[1]["sum"])]
        recent = [{"name": l.get("name") or "(без названия)", "price": l.get("price") or 0,
                   "stage": status_name.get(l.get("status_id"), "—")} for l in leads[:20]]
        return {"count": tc, "sum": ts, "stage_summary": stage_summary, "recent": recent}

    # разбивка по периодам (по дате создания сделки)
    now = time.time()
    lt = time.localtime(now)
    start_today = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    def created(l): return l.get("created_at") or 0
    periods = {
        "all":   summarize(all_leads),
        "today": summarize([l for l in all_leads if created(l) >= start_today]),
        "week":  summarize([l for l in all_leads if created(l) >= now - 7 * 86400]),
        "month": summarize([l for l in all_leads if created(l) >= now - 30 * 86400]),
    }
    allp = periods["all"]
    return {
        "account": CFG.get("AMO_SUBDOMAIN"),
        "currency": "сом",
        "pipelines": pipelines,
        "periods": periods,
        # верхний уровень = все сделки (для совместимости)
        "recent": allp["recent"],
        "stage_summary": allp["stage_summary"],
        "total_count": allp["count"],
        "total_sum": allp["sum"],
        "sampled": sampled,
        "updated": time.strftime("%H:%M:%S"),
    }

# кэш сводки amoCRM с фоновым обновлением (как у каталога — отвечаем мгновенно)
_ov = {"t": 0.0, "data": None, "refreshing": False}

def _refresh_overview():
    if _ov["refreshing"]:
        return
    _ov["refreshing"] = True
    try:
        _ov["data"] = build_overview()
        _ov["t"] = time.time()
    except Exception:
        pass
    finally:
        _ov["refreshing"] = False

def get_overview():
    """Мгновенно отдаёт сводку amoCRM из памяти; устаревшую обновляет фоном.
    Ждать приходится только при самой первой загрузке."""
    if _ov["data"] is not None:
        if time.time() - _ov["t"] > 60 and not _ov["refreshing"]:
            threading.Thread(target=_refresh_overview, daemon=True).start()
        return _ov["data"]
    _ov["data"] = build_overview()
    _ov["t"] = time.time()
    return _ov["data"]

# --- ChatPlace: общение по протоколу MCP ---
def chatplace_call(name, arguments):
    key = CFG.get("CHATPLACE_KEY", "")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}).encode("utf-8")
    req = urllib.request.Request("https://mcp.chatplace.io/mcp", data=body, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "Shturval/1.0",
    })
    with urllib.request.urlopen(req, timeout=25) as r:
        resp = json.loads(r.read().decode("utf-8"))
    # JSON-RPC-ошибка
    if resp.get("error"):
        err = resp["error"]
        raise RuntimeError(str(err.get("message") or err))
    result = resp.get("result", {})
    # ошибка на уровне инструмента (например отправка: "Chat not found",
    # "вне 24-часового окна" и т.п.) — ChatPlace отдаёт isError=true + текст
    if isinstance(result, dict) and result.get("isError"):
        txt = "ошибка ChatPlace"
        try:
            txt = result["content"][0]["text"]
        except Exception:
            pass
        raise RuntimeError(txt)
    try:
        return json.loads(result["content"][0]["text"])
    except Exception:
        return result

# ====== GPS-ТРЕКИНГ АВТОПАРКА (Wialon Remote API, хостинг GPS Realcom) ======
# Пробег считаем по одометру трекера (параметр io_16, метры) — сверено с суммой
# координат: расхождение до 2%. Расчёт долгий (13 машин × 3 запроса), поэтому
# считаем в фоне и отдаём из кэша; фронт опрашивает, пока не готово.
WIA_TZ = 6 * 3600                 # Бишкек, UTC+6
WIA_ODO_KEYS = ("io_16", "odometer", "total_mileage", "mileage", "can_mileage")
_WIA_SESS = []                    # пул sid для параллельных запросов
_WIA_LOCK = threading.Lock()
_TRACK_CACHE = {}                 # (company|period|interval) -> (ts, data)
_TRACK_CALC = set()               # какие ключи считаются прямо сейчас
_TRACK_TTL = 900                  # 15 минут

# Ручные соответствия «машина в Штурвале» → «объект в Wialon» там, где номера
# записаны с опечаткой или отсутствуют (проверено вручную 05.08.2026).
TRACK_ALIASES = {
    "аккорд (зелёный)": "honda accord зеленый",
    "аккорд (зеленый)": "honda accord зеленый",
    "к5": "к5 01kg950",
    "toyota camry 30": "camry 30.",
    "toyota camry 55": "камри 55",
    "toyota camry 70": "camry 01kg776aji",
    "accord темный": "honda accord 602axt",
    "accord тёмный": "honda accord 602axt",
    "honda step": "honda step баклажан",
    "honda step black": "honda step 01kg590akb",
    "honda odissey a": "honda odyssey 06kg041akj",
    "одиссей": "honda odyssey 06kg551aoj",
    "аккорд": "honda accord 06kg820aim",
    "срв": "honda crv",
    "seltos": "seltos",
}
# объекты, которые в расчёт не берём (владелец просил убрать)
TRACK_SKIP = ("uburu", "убару")

def wia_on():
    return bool(CFG.get("WIALON_HOST") and CFG.get("WIALON_TOKEN"))

# Режим «только просмотр»: к Wialon уходят ТОЛЬКО читающие вызовы. Команды трекерам
# (блокировка двигателя и т.п.) сюда намеренно не входят и отсекаются до обращения к сети.
WIA_READ_SVC = frozenset(("token/login", "core/search_items", "messages/load_interval",
                          "messages/load_last", "messages/unload"))

class WiaReadOnly(PermissionError):
    pass

def _wia_raw(svc, params, sid=None, timeout=90):
    if svc not in WIA_READ_SVC:
        raise WiaReadOnly("Wialon: разрешено только чтение, вызов %r запрещён" % (svc,))
    q = {"svc": svc, "params": json.dumps(params, ensure_ascii=False)}
    if sid:
        q["sid"] = sid
    url = CFG["WIALON_HOST"].rstrip("/") + "/wialon/ajax.html?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def wia_login():
    """Новая сессия по токену. Возвращает sid."""
    res = _wia_raw("token/login", {"token": CFG["WIALON_TOKEN"]}, timeout=40)
    if not isinstance(res, dict) or not res.get("eid"):
        raise RuntimeError("Wialon: вход по токену не удался (%s)" % str(res)[:120])
    return res["eid"]

def _wia_sess_get():
    """Берём свободную сессию из пула (get_messages привязан к своей сессии,
    поэтому параллелить можно только по разным sid)."""
    with _WIA_LOCK:
        if _WIA_SESS:
            return _WIA_SESS.pop()
    return wia_login()

def _wia_sess_put(sid):
    with _WIA_LOCK:
        if len(_WIA_SESS) < 6:
            _WIA_SESS.append(sid)

def wia_units(sid=None):
    """Список объектов с последней позицией (flags 1025 = база + последнее сообщение)."""
    own = sid is None
    sid = sid or _wia_sess_get()
    try:
        res = _wia_raw("core/search_items", {
            "spec": {"itemsType": "avl_unit", "propName": "sys_name",
                     "propValueMask": "*", "sortType": "sys_name"},
            "force": 1, "flags": 1025, "from": 0, "to": 0}, sid)
        return [u for u in (res.get("items") or [])
                if not any(s in (u.get("nm") or "").lower() for s in TRACK_SKIP)]
    finally:
        if own:
            _wia_sess_put(sid)

def _wia_odo(msgs):
    for m in msgs or []:
        p = m.get("p") or {}
        for k in WIA_ODO_KEYS:
            v = p.get(k)
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
    return None

def wia_mileage(uid, t_from, t_to, sid):
    """Пробег объекта за интервал, км = одометр в конце минус одометр в начале.
    ВАЖНО: грузим РОВНО по одному сообщению с каждого края (loadCount=1 и load_last).
    Полная выгрузка интервала съедала ~470 МБ на 13 машин и валила сервер по памяти."""
    a, n = None, 0
    for span in (48 * 3600, 7 * 86400, 31 * 86400):
        t_end = min(int(t_to), int(t_from) + span)
        r = _wia_raw("messages/load_interval", {"itemId": uid, "timeFrom": int(t_from),
                     "timeTo": t_end, "flags": 0, "flagsMask": 0, "loadCount": 1}, sid)
        n = (r or {}).get("count") or 0
        a = _wia_odo((r or {}).get("messages"))
        if a is not None or t_end >= int(t_to):
            break
    if a is None:
        return None, n
    r2 = _wia_raw("messages/load_last", {"itemId": uid, "lastTime": int(t_to), "lastCount": 1,
                  "flags": 0, "flagsMask": 0, "loadCount": 1}, sid)
    b = _wia_odo((r2 or {}).get("messages"))
    if b is None or b < a:
        return None, n
    return round((b - a) / 1000.0, 1), n

def track_bounds(period):
    """Границы периода → (t_from, t_to, подпись). Форматы: '7d', '30d',
    'YYYY-MM', 'YYYY-MM-DD:YYYY-MM-DD'. По умолчанию — 30 дней."""
    now = int(time.time())
    p = (period or "").strip()
    if p.endswith("d") and p[:-1].isdigit():
        days = max(1, min(370, int(p[:-1])))
        return now - days * 86400, now, "последние %d дн." % days
    if re.match(r"^\d{4}-\d{2}$", p):
        y, m = int(p[:4]), int(p[5:7])
        t1 = calendar.timegm((y, m, 1, 0, 0, 0, 0, 0)) - WIA_TZ
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        t2 = calendar.timegm((ny, nm, 1, 0, 0, 0, 0, 0)) - WIA_TZ
        return t1, min(t2, now), "%02d.%d" % (m, y)
    if re.match(r"^\d{4}-\d{2}-\d{2}:\d{4}-\d{2}-\d{2}$", p):
        a, b = p.split(":")
        t1 = calendar.timegm(tuple(int(x) for x in a.split("-")) + (0, 0, 0, 0, 0, 0)) - WIA_TZ
        t2 = calendar.timegm(tuple(int(x) for x in b.split("-")) + (0, 0, 0, 0, 0, 0)) - WIA_TZ + 86400
        return t1, min(t2, now), "%s — %s" % (_ru_date(a), _ru_date(b))
    return now - 30 * 86400, now, "последние 30 дн."

def _ru_date(iso):
    try:
        y, m, d = iso.split("-")
        return "%s.%s.%s" % (d, m, y)
    except Exception:
        return iso

def _track_norm(s):
    s = (s or "").lower()
    for a, b in (("к", "k"), ("а", "a"), ("в", "b"), ("е", "e"), ("о", "o"),
                 ("р", "p"), ("с", "c"), ("т", "t"), ("х", "x"), ("м", "m"), ("н", "h")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]", "", s)

def _track_plates(s):
    return set(re.findall(r"\d{2}[a-z]{0,2}\d{3}[a-z]{0,3}", _track_norm(s)))

def track_match(cars, units):
    """Сопоставляет машины Штурвала с объектами Wialon: сперва по госномеру,
    затем по ручному словарю TRACK_ALIASES. Возвращает {car_id: unit}."""
    out, used = {}, set()
    for c in cars:
        keys = _track_plates(c.get("plate", "")) | _track_plates(c.get("model", ""))
        hit = None
        for u in units:
            if u["id"] in used:
                continue
            if keys and (keys & _track_plates(u.get("nm", ""))):
                hit = u
                break
        if not hit:
            alias = TRACK_ALIASES.get((c.get("model") or "").strip().lower())
            if alias:
                for u in units:
                    if u["id"] in used:
                        continue
                    if _track_norm(alias) in _track_norm(u.get("nm", "")):
                        hit = u
                        break
        if hit:
            used.add(hit["id"])
            out[c.get("id")] = hit
    return out

def track_oil(doc):
    """Из расходов достаём замены масла по машинам: {модель: {date, sum, desc, ts}}.
    Замена — если в записи есть «замен» или сумма от 2500; иначе это долив."""
    last = {}
    for e in doc.get("expenses", []):
        txt = ((e.get("desc") or "") + " " + (e.get("cat") or "")).lower()
        if "масл" not in txt and "oil" not in txt:
            continue
        try:
            s = float(re.sub(r"[^\d.]", "", str(e.get("sum") or "0")) or 0)
        except Exception:
            s = 0
        # долив отличаем от замены: «3 л масла + антифриз в дорогу» — это долив,
        # даже если сумма крупная; замена — либо прямо написано «замена», либо цена работы
        topup = any(w in txt for w in ("долив", "антифриз", "дорог", "л масла", "л. масла"))
        if "замен" not in txt and (topup or s < 2500):
            continue
        d = (e.get("date") or "").strip()
        m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", d)
        if not m:
            continue
        ts = calendar.timegm((int(m.group(3)), int(m.group(2)), int(m.group(1)), 0, 0, 0, 0, 0)) - WIA_TZ
        key = (e.get("model") or "").strip().lower()
        if not key:
            continue                     # запись без машины (например «3 машины») — пропускаем
        if key not in last or ts > last[key]["ts"]:
            last[key] = {"date": d, "ts": ts, "sum": e.get("sum", ""), "desc": e.get("desc", "")}
    return last

def _track_build(company, period, interval_km):
    """Тяжёлый расчёт: пробег за период + пробег после замены масла. Идёт в фоне."""
    doc = rent_doc(company)
    cars = [c for c in doc.get("cars", []) if not str(c.get("status") or "").startswith("Прода")]
    units = wia_units()
    pairs = track_match(cars, units)
    t1, t2, label = track_bounds(period)
    oil = track_oil(doc)
    now = int(time.time())
    rows, lock = [], threading.Lock()

    def work(car):
        u = pairs.get(car.get("id"))
        if not u:
            return
        sid = _wia_sess_get()
        try:
            km, msgs = wia_mileage(u["id"], t1, t2, sid)
            o = oil.get((car.get("model") or "").strip().lower())
            after = None
            if o:
                after, _ = wia_mileage(u["id"], o["ts"], now, sid)
        finally:
            _wia_sess_put(sid)
        days = max(1.0, (t2 - t1) / 86400.0)
        pos = u.get("pos") or {}
        row = {"car_id": car.get("id"), "model": car.get("model", ""), "plate": car.get("plate", ""),
               "unit": u.get("nm", ""), "unit_id": u["id"],
               "km": km, "per_day": round(km / days, 1) if km is not None else None,
               "msgs": msgs,
               "oil_date": (o or {}).get("date", ""), "oil_sum": (o or {}).get("sum", ""),
               "oil_km": after,
               "last_seen": pos.get("t", 0), "speed": pos.get("s", 0),
               "lat": pos.get("y"), "lon": pos.get("x")}
        # статус по маслу
        if not o:
            row["oil_state"] = "none"
        elif after is None:
            row["oil_state"] = "unknown"
        else:
            left = interval_km - after
            per = row["per_day"] or 0
            if left <= 0:
                row["oil_state"] = "due"
            elif per > 0 and left / per <= 7:
                row["oil_state"] = "soon"
            elif after >= interval_km * 0.8:
                row["oil_state"] = "soon"
            else:
                row["oil_state"] = "ok"
            row["oil_left"] = round(left, 0)
            row["oil_eta_days"] = int(left / per) if per > 0 and left > 0 else None
        with lock:
            rows.append(row)

    threads = []
    for c in cars:
        t = threading.Thread(target=work, args=(c,), daemon=True)
        threads.append(t)
        t.start()
        while sum(1 for x in threads if x.is_alive()) >= 3:
            time.sleep(0.2)
    for t in threads:
        t.join(timeout=300)

    rows.sort(key=lambda r: -(r["km"] or -1))
    total = sum(r["km"] or 0 for r in rows)
    unmatched = [c.get("model", "") for c in cars if c.get("id") not in pairs]
    return {"ready": True, "period": period or "30d", "period_label": label,
            "from": t1, "to": t2, "interval_km": interval_km,
            "rows": rows, "total_km": round(total, 0),
            "avg_km": round(total / len(rows), 0) if rows else 0,
            "unmatched": unmatched, "units_total": len(units),
            "synced": time.strftime("%d.%m.%Y %H:%M", time.gmtime(time.time() + WIA_TZ))}

def track_get(company, period, interval_km):
    """Отдаёт готовый расчёт из кэша; если его нет — запускает фоновый и просит подождать."""
    if not wia_on():
        return {"ready": True, "off": True, "rows": [],
                "error": "GPS не подключён: нет WIALON_HOST / WIALON_TOKEN"}
    key = (company, period or "30d", int(interval_km))
    hit = _TRACK_CACHE.get(key)
    if hit and (time.time() - hit[0]) < _TRACK_TTL:
        return hit[1]

    def worker():
        try:
            data = _track_build(company, period, int(interval_km))
            _TRACK_CACHE[key] = (time.time(), data)
        except Exception as e:
            _TRACK_CACHE[key] = (time.time(), {"ready": True, "rows": [],
                                               "error": "GPS: %s" % e})
        finally:
            _TRACK_CALC.discard(key)
            # протухшие расчёты (другие периоды/интервалы) не держим: при запросе их всё равно
            # пересчитывают заново
            try:
                now = time.time()
                for k, (t, _v) in list(_TRACK_CACHE.items()):
                    if k != key and now - t >= _TRACK_TTL:
                        _TRACK_CACHE.pop(k, None)
            except Exception:
                pass

    if key not in _TRACK_CALC:
        _TRACK_CALC.add(key)
        threading.Thread(target=worker, daemon=True).start()
    return {"ready": False, "status": "Считаю пробег по трекерам…"}

# ====== GPS-ПУЛЬТ (только просмотр): где машины сейчас, история за день, пробег ======
# Страница gps.html в отдельной вкладке. Команд трекерам нет: см. WIA_READ_SVC.
# Память: сервер и так живёт впритык к 512 МБ, поэтому в процессе держим только маленький
# снимок позиций, а историю пропускаем транзитом — одна машина, один день, один запрос за раз.
import math

GPS_LIVE_FLAGS = 0x203401   # база + позиция и последнее сообщение + датчики + счётчики + связь
GPS_LIVE_TTL = 5            # снимок позиций живёт 5 с: сколько бы вкладок ни было открыто
GPS_STALE_S = 600           # при сбое Wialon показываем последний снимок, если ему меньше 10 минут
GPS_CARS_TTL = 120          # список машин меняется редко, а документ аренды большой
GPS_FRESH_S = 300           # «едет» и «заведена» верим, только если сигнал моложе 5 минут
GPS_OFFLINE_S = 3600        # молчит больше часа — «нет сигнала»
GPS_MOVING_KMH = 3          # ниже этой скорости стоит (дрожание GPS)
GPS_HIST_DAYS = 92          # насколько назад можно смотреть историю
GPS_HIST_MAX_MSGS = 3000    # потолок сообщений за один запрос (активная машина: ~1500 в сутки)
GPS_PTS_MAX = 1500          # потолок точек трека в ответе
GPS_STOPS_MAX = 200
GPS_KM_MAX_DAYS = 92
GPS_KM_BYDAY_MAX = 31
GPS_KM_TTL = 900
GPS_KM_CACHE_MAX = 64
GPS_RSS_GUARD_MB = 450      # память на пределе — тяжёлые запросы отклоняем, а не падаем
GPS_VERSION = "1.0"
GPS_HIDE_PARAMS = ("iccid", "io_11", "io_14")   # номера SIM-карт на экране не нужны

_GPS_SID = {}               # "live"/"hist"/"km" → sid: у каждой задачи своя сессия, они не мешают друг другу
_GPS_SID_LOCKS = {"live": threading.Lock(), "hist": threading.Lock(), "km": threading.Lock()}
_GPS_TOKEN_FL = {"fl": None}
_GPS_LIVE = {"data": None, "params": {}}
_GPS_LIVE_LOCK = threading.Lock()
_GPS_HIST_LOCK = threading.Lock()
_GPS_KM_LOCK = threading.Lock()
_GPS_CARS = {}
_GPS_KM_CACHE = {}
# Вход по личной ссылке: виртуальный пользователь, которому открыто только чтение карты.
_GPS_VIEW_USER = {"name": "GPS-ссылка", "login": "gps-view", "sections": ["rent_gps"],
                  "company": COMPANY_ID, "owner": False, "gps_view": True}

class WiaError(Exception):
    """Wialon ответил кодом ошибки."""
    def __init__(self, code, svc=""):
        Exception.__init__(self, "Wialon error %s" % code)
        self.code = code
        self.svc = svc

def _gps_view_user(got):
    """Пользователь по ключу из личной ссылки. Нет или слишком короткий ключ на сервере — ссылка не работает."""
    key = (CFG.get("GPS_VIEW_KEY") or "").strip()
    got = (got or "").strip()
    if len(key) < 24 or not got:
        return None
    return _GPS_VIEW_USER if hmac.compare_digest(key.encode("utf-8"), got.encode("utf-8")) else None

def _gps_errmsg(e):
    """Понятный текст для экрана. Текст исключения наружу не отдаём: в адресе запроса к Wialon есть токен."""
    if isinstance(e, WiaError):
        return {1: "Сессия Wialon сброшена, повторите",
                7: "Нет прав на чтение у ключа Wialon",
                1001: "Нет сообщений за этот период",
                1003: "Трекеры сейчас заняты, повторите"}.get(e.code, "Ошибка Wialon %s" % e.code)
    return "Сервер трекеров не отвечает"

def _gps_log(where, e):
    print("[gps] %s: %s %s" % (where, type(e).__name__, getattr(e, "code", "")))

def _gps_sid(kind, force=False):
    if not force and _GPS_SID.get(kind):
        return _GPS_SID[kind]
    with _GPS_SID_LOCKS[kind]:        # медленный вход для истории не задерживает живые позиции
        if force or not _GPS_SID.get(kind):
            res = _wia_raw("token/login", {"token": CFG["WIALON_TOKEN"]}, timeout=20)
            if not isinstance(res, dict) or not res.get("eid"):
                raise WiaError((res or {}).get("error", 0) if isinstance(res, dict) else 0, "token/login")
            _GPS_SID[kind] = res["eid"]
            try:
                _GPS_TOKEN_FL["fl"] = json.loads(res.get("token") or "{}").get("fl")
            except Exception:
                pass
        return _GPS_SID[kind]

def _gps_call(kind, svc, params, timeout=60):
    """Вызов Wialon в своей сессии. Протухшую сессию (error 1) лечим одним перелогином и повтором."""
    sid = _gps_sid(kind)
    res = _wia_raw(svc, params, sid, timeout)
    if isinstance(res, dict) and res.get("error") == 1:
        sid = _gps_sid(kind, force=_GPS_SID.get(kind) == sid)   # другой поток мог уже перелогиниться
        res = _wia_raw(svc, params, sid, timeout)
    if isinstance(res, dict) and res.get("error"):
        raise WiaError(res["error"], svc)
    return res

def _gps_cars():
    """Машины обоих кабинетов проката: только то, что нужно карте. Кабинеты сопоставляются по очереди."""
    now = time.time()
    hit = _GPS_CARS.get("v")
    if hit and now - hit[0] < GPS_CARS_TTL:
        return hit[1]
    groups = []
    try:
        for br in ("",) + tuple(sorted(RENT_BRANCHES)):
            _REQ.rent_branch = br
            d = rent_doc(COMPANY_ID)
            active = set()
            for r in d.get("rentals", []):
                st = str(r.get("status") or "").lower()
                if st and "заверш" not in st:
                    active.add((r.get("model") or "").strip().lower())
            rows = []
            for c in d.get("cars", []):
                man = (c.get("status") or "").strip()
                if man.startswith("Прода"):
                    continue
                if "ремонт" in man.lower():
                    live = man
                else:
                    live = "В аренде" if (c.get("model") or "").strip().lower() in active else "Свободна"
                rows.append({"id": c.get("id"), "model": c.get("model", ""), "plate": c.get("plate", ""),
                             "status_live": live})
            groups.append(rows)
    finally:
        _REQ.rent_branch = ""
    if hit and not any(groups):       # база моргнула — не теряем названия машин на карте
        return hit[1]
    _GPS_CARS["v"] = (now, groups)
    return groups

def _gps_loose_match(cars, units):
    """Вторая попытка для подписей на карте: в учёте номера бывают с опечаткой в букве или без «KG»,
    поэтому сверяем цифры номера, а затем слово из названия модели, если совпадение единственное."""
    out, used = {}, set()
    def digits(s):
        return set(d for d in (re.sub(r"\D", "", p) for p in _track_plates(s)) if len(d) >= 5)
    for c in cars:
        keys = digits(c.get("plate", "")) | digits(c.get("model", ""))
        hits = [u for u in units if u["id"] not in used and keys & digits(u.get("nm", ""))]
        if len(hits) == 1:
            out[c.get("id")] = hits[0]
            used.add(hits[0]["id"])
    for c in cars:
        if c.get("id") in out:
            continue
        words = [_track_norm(w) for w in re.split(r"\s+", c.get("model") or "") if len(w) >= 4]
        hits = [u for u in units if u["id"] not in used and any(w and w in _track_norm(u.get("nm", "")) for w in words)]
        if len(hits) == 1:
            out[c.get("id")] = hits[0]
            used.add(hits[0]["id"])
    return out

def _gps_pairs(groups, units):
    """Какая машина на каком объекте Wialon → ({unit_id: машина}, машины без трекера)."""
    by_unit, no_tracker, rest = {}, [], list(units)
    for cars in groups:
        pairs = track_match(cars, rest)
        taken = set(u["id"] for u in pairs.values())
        pairs.update(_gps_loose_match([c for c in cars if c.get("id") not in pairs],
                                      [u for u in rest if u["id"] not in taken]))
        for c in cars:
            u = pairs.get(c.get("id"))
            if u:
                by_unit[u["id"]] = c
            else:
                no_tracker.append(c)
        used = set(u["id"] for u in pairs.values())
        rest = [u for u in rest if u["id"] not in used]
    return by_unit, no_tracker

def _gps_parse_unit(u, now):
    """Объект Wialon → плоская запись для карты. Сырые параметры дальше не идут."""
    pos = u.get("pos") or {}
    lmsg = u.get("lmsg") or {}
    p = lmsg.get("p") or {}
    ign = blk = volt = None
    sens = u.get("sens") or {}
    for s in (sens.values() if isinstance(sens, dict) else sens):
        if not isinstance(s, dict):
            continue
        t, name, par = (s.get("t") or "").lower(), (s.get("n") or "").lower(), s.get("p")
        if t == "engine operation" and ign is None:
            ign = p.get(par)
        elif t == "digital" and "глуш" in name and blk is None:
            blk = p.get(par)
        elif t == "voltage" and volt is None:
            volt = p.get(par)
    last_t = max(int(pos.get("t") or 0), int(lmsg.get("t") or 0)) or None
    age = int(now - last_t) if last_t else None
    pos_age = int(now - pos["t"]) if pos.get("t") else None
    speed = pos.get("s") or 0
    row = {"unit_id": u.get("id"), "unit": u.get("nm", ""),
           "lat": pos.get("y"), "lon": pos.get("x"), "speed": speed, "course": pos.get("c"),
           "sats": pos.get("sc"), "pos_t": pos.get("t"), "pos_age_s": pos_age, "last_t": last_t, "age_s": age,
           "online": u.get("netconn") == 1,
           "ignition": None if ign is None else bool(ign),
           "blocked": None if blk is None else bool(blk),
           "volt": volt, "odo": u.get("cnm"), "engine_h": u.get("cneh")}
    row["state"] = _gps_state(row)
    return row

def _gps_state(r):
    """едет / стоит заведённая / на парковке / нет сигнала. Передачу (P/D) трекеры не передают."""
    if r.get("lat") is None or r.get("age_s") is None or r["age_s"] > GPS_OFFLINE_S:
        return "offline"
    if r["age_s"] <= GPS_FRESH_S:
        pos_age = r.get("pos_age_s")
        if (r.get("speed") or 0) >= GPS_MOVING_KMH and (pos_age is None or pos_age <= GPS_FRESH_S):
            return "moving"
        if r.get("ignition"):
            return "idle"
    return "parked"

def _gps_live_build(units):
    now = int(time.time())
    try:
        groups = _gps_cars()
    except Exception as e:            # без названий машин карта всё равно должна работать
        _gps_log("cars", e)
        groups = []
    by_unit, no_tracker = _gps_pairs(groups, units)
    cars, counts, params = [], {"units": 0, "moving": 0, "idle": 0, "parked": 0, "offline": 0}, {}
    for u in units:
        row = _gps_parse_unit(u, now)
        c = by_unit.get(u.get("id"))
        row.update({"car_id": (c or {}).get("id"), "model": (c or {}).get("model", ""),
                    "plate": (c or {}).get("plate", ""), "status_live": (c or {}).get("status_live", "")})
        cars.append(row)
        counts["units"] += 1
        counts[row["state"]] += 1
        lm = u.get("lmsg") or {}
        params[u.get("id")] = {"t": lm.get("t"), "p": dict((k, v) for k, v in (lm.get("p") or {}).items()
                                                           if k not in GPS_HIDE_PARAMS)}
    _GPS_LIVE["params"] = params          # замещается целиком, ничего не накапливается
    return {"ok": True, "readonly": True, "stale": False, "ts": now, "cars": cars,
            "no_tracker": [{"car_id": c.get("id"), "model": c.get("model", ""), "plate": c.get("plate", ""),
                            "status_live": c.get("status_live", "")} for c in no_tracker],
            "counts": counts}

def _gps_live_stale(old, msg):
    if old and time.time() - old["ts"] < GPS_STALE_S:
        return dict(old, ok=False, stale=True, error=msg)
    return {"ok": False, "readonly": True, "stale": True, "error": msg, "ts": int(time.time()), "cars": [],
            "no_tracker": [], "counts": {"units": 0, "moving": 0, "idle": 0, "parked": 0, "offline": 0}}

def _gps_live():
    """Снимок всех машин. Кэш 5 с: в Wialon ходит один поток, остальные берут готовое."""
    data = _GPS_LIVE["data"]
    if data and time.time() - data["ts"] < GPS_LIVE_TTL:
        return data
    if not _GPS_LIVE_LOCK.acquire(timeout=25):
        return _gps_live_stale(data, "Сервер трекеров не отвечает")
    try:
        data = _GPS_LIVE["data"]
        if data and time.time() - data["ts"] < GPS_LIVE_TTL:
            return data
        try:
            res = _gps_call("live", "core/search_items", {
                "spec": {"itemsType": "avl_unit", "propName": "sys_name",
                         "propValueMask": "*", "sortType": "sys_name"},
                "force": 1, "flags": GPS_LIVE_FLAGS, "from": 0, "to": 0}, timeout=20)
            fresh = _gps_live_build(res.get("items") or [])
            _GPS_LIVE["data"] = fresh
            return fresh
        except Exception as e:
            _gps_log("live", e)
            return _gps_live_stale(data, _gps_errmsg(e))
    finally:
        _GPS_LIVE_LOCK.release()

def _gps_unit_arg(q):
    """id объекта из запроса. Принимаем только объекты из текущего списка, чужие id в Wialon не уходят."""
    s = (q.get("unit", [""])[0] or "").strip()
    if not re.match(r"^\d{1,10}$", s):
        return None
    uid = int(s)
    return uid if any(c.get("unit_id") == uid for c in _gps_live().get("cars", [])) else None

def _gps_day_bounds(s):
    """'YYYY-MM-DD' → (начало, конец) суток по Бишкеку. None — неверная дата или вне окна истории."""
    import datetime
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", s or ""):
        return None
    y, m, d = (int(x) for x in s.split("-"))
    try:
        datetime.date(y, m, d)
    except Exception:
        return None
    t0 = calendar.timegm((y, m, d, 0, 0, 0, 0, 0)) - WIA_TZ
    now = int(time.time())
    if t0 > now or t0 < now - (GPS_HIST_DAYS + 1) * 86400:
        return None
    return t0, min(t0 + 86399, now)

def _gps_haversine(a_lat, a_lon, b_lat, b_lon):
    """Расстояние между точками, км."""
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))

def _gps_track_reduce(msgs, min_stop):
    """Один проход по сообщениям дня: точки трека (прорежены), стоянки, пробег, время в движении."""
    pts, stops = [], []
    km_geo, moving_s, vmax = 0.0, 0, 0
    min_lat = min_lon = max_lat = max_lon = None
    first_t = last_t = None
    prev = kept = run = None        # prev/kept: (lat, lon, t, s); run: текущая серия «стоит»

    def add_stop(lat, lon, t0, t1, open_start=False, open_end=False):
        if len(stops) >= GPS_STOPS_MAX:
            return
        st = {"lat": round(lat, 6), "lon": round(lon, 6), "from": t0, "to": t1, "dur_s": t1 - t0}
        if open_start:
            st["open_start"] = True
        if open_end:
            st["open_end"] = True
        stops.append(st)

    for m in msgs:
        pos = m.get("pos") or {}
        lat, lon, t = pos.get("y"), pos.get("x"), pos.get("t") or m.get("t")
        if lat is None or lon is None or not t or (not lat and not lon):
            continue
        if pos.get("sc") is not None and pos["sc"] < 3:
            continue                    # плохой приём: координаты ненадёжны
        s = pos.get("s") or 0
        if s <= 250:
            vmax = max(vmax, s)
        if first_t is None:
            first_t = t
            min_lat = max_lat = lat
            min_lon = max_lon = lon
        last_t = t
        min_lat, max_lat = min(min_lat, lat), max(max_lat, lat)
        min_lon, max_lon = min(min_lon, lon), max(max_lon, lon)
        dt = dist = 0
        if prev:
            dt = t - prev[2]
            dist = _gps_haversine(prev[0], prev[1], lat, lon)
            if dt > 0 and dist / (dt / 3600.0) <= 200:     # отсекаем «прыжки» GPS
                km_geo += dist
            if dt <= 300 and (s > GPS_MOVING_KMH or prev[3] > GPS_MOVING_KMH):
                moving_s += dt
            if run is not None and dt >= min_stop and dist > 0.5:   # трекер молчал, а машина оказалась в другом месте
                if run["t1"] - run["t0"] >= min_stop:
                    add_stop(run["lat"], run["lon"], run["t0"], run["t1"], open_start=run["first"])
                run = None
        if s <= GPS_MOVING_KMH:
            if run is None:
                run = {"t0": t, "t1": t, "lat": lat, "lon": lon, "n": 1, "first": prev is None}
                if prev and dt >= min_stop and dist <= 0.5:   # трекер молчал, пока машина стояла
                    run["t0"] = prev[2]
            else:
                run["t1"] = t
                run["n"] += 1
                run["lat"] += (lat - run["lat"]) / run["n"]
                run["lon"] += (lon - run["lon"]) / run["n"]
        else:
            if run is not None:
                if t - run["t0"] >= min_stop:
                    add_stop(run["lat"], run["lon"], run["t0"], t, open_start=run["first"])
                run = None
            elif prev and dt >= min_stop and dist <= 0.5:
                add_stop(prev[0], prev[1], prev[2], t)
        if kept is None or _gps_haversine(kept[0], kept[1], lat, lon) >= 0.015 \
                or (s > GPS_MOVING_KMH and t - kept[2] >= 60):
            kept = (lat, lon, t, s)
            pts.append([round(lat, 6), round(lon, 6), t, s])
        prev = (lat, lon, t, s)
    if run is not None and run["t1"] - run["t0"] >= min_stop:
        add_stop(run["lat"], run["lon"], run["t0"], run["t1"], open_start=run["first"], open_end=True)
    if prev and kept and kept[2] != prev[2]:
        pts.append([round(prev[0], 6), round(prev[1], 6), prev[2], prev[3]])
    if len(pts) > GPS_PTS_MAX:
        last = pts[-1]
        pts = pts[::int(math.ceil(len(pts) / float(GPS_PTS_MAX)))]
        if pts[-1] is not last:
            pts.append(last)
    a, b = _wia_odo(msgs), _wia_odo(msgs[::-1])
    km, src = round(km_geo, 1), "geo"
    if a is not None and b is not None and b >= a and (b - a) / 1000.0 <= 2000:
        km, src = round((b - a) / 1000.0, 1), "odometer"
    return {"km": km if first_t is not None else None, "km_src": src, "km_geo": round(km_geo, 1),
            "moving_s": moving_s, "max_speed": vmax, "first_t": first_t, "last_t": last_t,
            "bounds": [[min_lat, min_lon], [max_lat, max_lon]] if first_t is not None else None,
            "points": pts, "stops": stops}

def _gps_history(unit_id, t0, t1, min_stop):
    """Трек, стоянки и километры одной машины за одни сутки. Без кэша, один запрос за раз на процесс."""
    if _mem_rss_mb() > GPS_RSS_GUARD_MB:
        print("[gps] history отказ: память %.0f МБ" % _mem_rss_mb())
        return 503, {"ok": False, "error": "Сервер сейчас перегружен, повторите через минуту", "retry": 60}
    if not _GPS_HIST_LOCK.acquire(timeout=0.1):
        return 503, {"ok": False, "error": "История уже загружается, повторите через 5 секунд", "retry": 5}
    res = msgs = None
    loaded = False
    try:
        try:
            res = _gps_call("hist", "messages/load_interval", {
                "itemId": unit_id, "timeFrom": t0, "timeTo": t1, "flags": 1, "flagsMask": 65281,
                "loadCount": GPS_HIST_MAX_MSGS}, timeout=60)
            loaded = True
        except WiaError as e:
            if e.code != 1001:
                raise
            res = {}
        msgs = (res or {}).get("messages") or []
        out = _gps_track_reduce(msgs, min_stop)
        out.update({"ok": True, "unit_id": unit_id, "from": t0, "to": t1, "min_stop": min_stop,
                    "msgs": len(msgs), "truncated": len(msgs) >= GPS_HIST_MAX_MSGS, "next_from": None})
        if out["truncated"]:
            out["next_from"] = int(msgs[-1].get("t") or t1) + 1
        return 200, out
    except WiaError as e:
        _gps_log("history", e)
        if e.code == 1003:
            return 503, {"ok": False, "error": _gps_errmsg(e), "retry": 10}
        return 200, {"ok": False, "error": _gps_errmsg(e)}
    except Exception as e:
        _gps_log("history", e)
        return 200, {"ok": False, "error": _gps_errmsg(e)}
    finally:
        if loaded:
            try:
                _gps_call("hist", "messages/unload", {}, timeout=20)
            except Exception:
                pass
        res = msgs = None
        _GPS_HIST_LOCK.release()
        _mem_release()

def _gps_odo_at(uid, t):
    """Одометр последнего сообщения не позже момента t, метры. Грузим ровно одно сообщение."""
    try:
        r = _gps_call("km", "messages/load_last", {"itemId": uid, "lastTime": t, "lastCount": 1,
                                                  "flags": 0, "flagsMask": 0, "loadCount": 1})
    except WiaError as e:
        if e.code != 1001:
            raise
        return None
    return _wia_odo((r or {}).get("messages"))

def _gps_km_between(a, b):
    return None if a is None or b is None or b < a else round((b - a) / 1000.0, 1)

def _gps_km(unit_id, d_from, d_to, by_day):
    """Километры за период и по дням. День = одометр в конце дня минус одометр в конце предыдущего:
    одно обращение на день. До Wialon с сервера далеко, поэтому каждое обращение на счету."""
    b0, b1 = _gps_day_bounds(d_from), _gps_day_bounds(d_to)
    if not b0 or not b1 or b0[0] > b1[0]:
        return 400, {"ok": False, "error": "Неверный период"}
    n_days = (b1[0] - b0[0]) // 86400 + 1
    if n_days > (GPS_KM_BYDAY_MAX if by_day else GPS_KM_MAX_DAYS):
        return 400, {"ok": False, "error": "Слишком длинный период"}
    key = (unit_id, d_from, d_to, by_day)
    hit = _GPS_KM_CACHE.get(key)
    if hit and time.time() - hit[0] < GPS_KM_TTL:
        return 200, hit[1]
    if not _GPS_KM_LOCK.acquire(timeout=0.1):
        return 503, {"ok": False, "error": "Пробег уже считается, повторите через 10 секунд", "retry": 10}
    loaded = False
    try:
        start = _gps_odo_at(unit_id, b0[0] - 1)
        out = {"ok": True, "unit_id": unit_id, "from": d_from, "to": d_to}
        if by_day:
            out["days"] = []
            prev = start
            for i in range(n_days):
                t0 = b0[0] + i * 86400
                cur = _gps_odo_at(unit_id, min(t0 + 86399, b1[1]))
                out["days"].append({"date": time.strftime("%Y-%m-%d", time.gmtime(t0 + WIA_TZ)),
                                    "km": _gps_km_between(prev, cur)})
                if cur is not None:
                    prev = cur
            vals = [x["km"] for x in out["days"] if x["km"] is not None]
            out["km"] = round(sum(vals), 1) if vals else None
        else:
            out["km"] = _gps_km_between(start, _gps_odo_at(unit_id, b1[1]))
        _GPS_KM_CACHE[key] = (time.time(), out)
        while len(_GPS_KM_CACHE) > GPS_KM_CACHE_MAX:
            _GPS_KM_CACHE.pop(min(_GPS_KM_CACHE, key=lambda k: _GPS_KM_CACHE[k][0]), None)
        loaded = True
        return 200, out
    except WiaError as e:
        _gps_log("km", e)
        if e.code == 1003:
            return 503, {"ok": False, "error": _gps_errmsg(e), "retry": 10}
        return 200, {"ok": False, "error": _gps_errmsg(e)}
    except Exception as e:
        _gps_log("km", e)
        return 200, {"ok": False, "error": _gps_errmsg(e)}
    finally:
        if loaded:
            try:
                _gps_call("km", "messages/unload", {}, timeout=20)
            except Exception:
                pass
        _GPS_KM_LOCK.release()

def _gps_status():
    """Самопроверка для владельца: режим просмотра, права ключа Wialon, память."""
    try:
        _gps_sid("live")
    except Exception as e:
        _gps_log("status", e)
    fl = _GPS_TOKEN_FL.get("fl")
    data = _GPS_LIVE["data"]
    return {"ok": True, "readonly": True, "version": GPS_VERSION,
            "token_flags": hex(fl) if isinstance(fl, int) else None,
            "token_can_send_commands": bool(fl & 0x2000) if isinstance(fl, int) else None,
            "svc_allowed": sorted(WIA_READ_SVC),
            "view_link": len((CFG.get("GPS_VIEW_KEY") or "").strip()) >= 24,
            "units": data["counts"]["units"] if data else None,
            "live_age_s": int(time.time() - data["ts"]) if data else None,
            "rss_mb": _mem_rss_mb(), "guard_mb": GPS_RSS_GUARD_MB, "hist_days": GPS_HIST_DAYS}

# ====== АВТО-ВОРОНКА: классификация чатов по содержанию переписки ======
# Ключевые слова (нижний регистр). Достаточно вхождения подстроки.
PAY_KW = ["оплат", "оплачено", "оплатил", "перевел", "перевёл", "перевела", "перечислил",
          "скинул чек", "скинула чек", "отправил чек", "отправила чек", "чек отправ",
          "квитанц", "вот чек", "чек вот", "perevel", "paid", "төлөдү", "акча салдым"]
REJECT_KW = ["не надо", "не нужно", "ненужно", "не интерес", "неинтерес", "передума",
             "не буду", "откаж", "спасибо, не", "спасибо не", "в другой раз", "не подойд",
             "не актуально", "уже купил", "купил в другом", "дорого для меня", "керек эмес"]
PRICE_KW = ["цена", "цену", "сколько стоит", "сколько за", "сколько будет", "стоит",
            "по чем", "почем", "почём", "прайс", "стоимост", "канча турат", "канча",
            "баасы"]

def classify_chat(arr):
    """Простое и точное правило по запросу владельца:
    - ответил ЖИВОЙ менеджер (side == "operator") → «В обработке»;
    - ответил только бот (ai_assistant) или никто → остаётся «Новая заявка».
    Стадии Ожидает оплаты/Готов к отправке/В пути/Клиент получил товар ставит менеджер вручную (перетаскиванием)."""
    has_human = any(m.get("side") == "operator" for m in arr)
    return "В обработке" if has_human else "Новая заявка"

def last_from_client(arr):
    """True, если последнее СОДЕРЖАТЕЛЬНОЕ сообщение — от клиента (мы не ответили).
    arr приходит от chats_messages (новые сверху)."""
    for m in arr:
        x = (m.get("message") or "").strip()
        if not x or x.endswith("Label") or x.endswith("StatusLabel"):
            continue
        return m.get("side") == "client"
    return False

_chat_stages = {}          # chat_id -> стадия воронки
_chat_unread = {}          # chat_id -> True, если ждёт ответа (последнее сообщение от клиента)
_chat_stages_t = 0

_analyze_idx = 0  # курсор по списку чатов — анализируем малыми порциями по кругу

def _chat_analyzer():
    """Фоновый поток: БЕРЕЖНО (по чуть-чуть) анализирует чаты и раскладывает по воронке.
    ChatPlace жёстко лимитирует запросы (429), поэтому: переиспользуем кэш списка чатов,
    обрабатываем по 5 чатов за цикл, последовательно, с паузами; на 429 — отступаем."""
    global _analyze_idx
    time.sleep(20)  # дать серверу прогреться, не стучаться сразу
    while True:
        slept = 60
        try:
            if CFG.get("CHATPLACE_KEY"):
                data = cached("chats", 30, build_chats)      # тот же кэш, без лишнего вызова
                items = data.get("chats", []) if isinstance(data, dict) else []
                if items:
                    if _analyze_idx >= len(items):
                        _analyze_idx = 0
                    batch = items[_analyze_idx:_analyze_idx + 5]
                    _analyze_idx += 5
                    for it in batch:
                        cid = it.get("id")
                        if not cid:
                            continue
                        try:
                            r = chatplace_call("chats_messages", {"chatId": cid, "limit": 20})
                            arr = r if isinstance(r, list) else r.get("items", [])
                            _chat_stages[cid] = classify_chat(arr)
                            _chat_unread[cid] = last_from_client(arr)
                        except urllib.error.HTTPError as e:
                            if e.code == 429:
                                slept = 180  # лимит — отдыхаем подольше
                                break
                        except Exception:
                            pass
                        time.sleep(2.5)      # пауза между запросами — бережём лимит
        except Exception:
            pass
        time.sleep(slept)

_chats_last = {"source": "Instagram", "updated": "", "today": 0, "active": 0,
               "total": 0, "analyzed": 0, "chats": []}

def build_chats():
    """Список чатов. Если ChatPlace ответил 429/ошибкой — отдаём прошлый успешный
    результат, чтобы платформа не падала в 502."""
    global _chats_last
    try:
        res = chatplace_call("chats_list", {"limit": 200})
    except Exception:
        return _chats_last
    items = res.get("items", []) if isinstance(res, dict) else []
    now = time.time(); lt = time.localtime(now)
    start_today = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    today = sum(1 for it in items if (it.get("lastMessageAt") or 0) >= start_today)
    active = sum(1 for it in items if it.get("statusName") == "active")
    chats = []
    for it in items:
        ts = it.get("lastMessageAt")
        tm = time.strftime("%H:%M", time.localtime(ts)) if ts else ""
        chats.append({"id": it.get("id"), "name": it.get("clientName", "клиент"),
                      "time": tm, "status": it.get("statusName", ""), "ts": ts or 0,
                      "stage": _chat_stages.get(it.get("id"), ""),
                      "unread": bool(_chat_unread.get(it.get("id"), False))})
    _chats_last = {"source": "Instagram", "updated": time.strftime("%H:%M:%S"),
                   "today": today, "active": active, "total": len(items),
                   "analyzed": len(_chat_stages), "chats": chats}
    return _chats_last

def build_chat_messages(cid):
    res = chatplace_call("chats_messages", {"chatId": cid, "limit": 40})
    arr = res if isinstance(res, list) else res.get("items", [])
    msgs = []
    for m in reversed(arr):
        x = (m.get("message") or "").strip()
        # пропускаем пустые и служебные технические сообщения
        if not x or x.endswith("Label") or x.endswith("StatusLabel"):
            continue
        ts = m.get("createdAt") or 0
        tm = time.strftime("%H:%M", time.localtime(ts)) if ts else ""
        msgs.append({"t": ("in" if m.get("side") == "client" else "out"),
                     "x": x, "ts": ts, "tm": tm, "id": m.get("id", "")})
    return {"msgs": msgs}

# ===== Instagram напрямую (Meta Graph API), без ChatPlace =====
# Подключение через «Instagram Login» (graph.instagram.com). Один Штурвал — много аккаунтов.
IG_GRAPH = "https://graph.instagram.com/v21.0"

def ig_accounts():
    """Все подключённые Instagram-аккаунты компаний ЭТОГО деплоя (одна компания — обычный
    режим, несколько — ниша, см. NICHE_COMPANIES): {ig_id, username, token, company_id}."""
    if not supa_on():
        return []
    try:
        _co_list = ",".join(_q(c) for c in NICHE_COMPANIES)
        return _supa("GET", "ig_accounts",
                     "?company_id=in.(%s)&select=*" % _co_list) or []
    except Exception:
        return []

def _my_ig_accounts():
    """Аккаунты ТОЛЬКО компании текущего залогиненного — то, что реально можно отдавать
    в ответ на API-запрос (в отличие от ig_accounts(), которая нарочно нишевая, для
    маршрутизации входящих вебхуков по всей нише)."""
    co = _req_company()
    return [a for a in ig_accounts() if a.get("company_id") == co]

def _ig_account_owned(account_id):
    """Прежде чем отправить что-то ОТ имени account_id (пришёл прямо в теле запроса от
    браузера) — проверяем, что этот аккаунт правда принадлежит компании залогиненного.
    Без этого внутри ниши компания А могла бы писать клиентам компании Б её же токеном."""
    return (ig_account_map().get(str(account_id)) or {}).get("company_id") == _req_company()

def ig_account_map():
    """ig_id -> запись аккаунта (для маршрутизации сообщений по аккаунтам)."""
    return {str(a.get("ig_id")): a for a in ig_accounts() if a.get("ig_id")}

def ig_token_for(account_id):
    """Токен того аккаунта, НА который пришло сообщение (account_id = recipient_id из webhook)."""
    a = ig_account_map().get(str(account_id))
    if a and a.get("token"):
        return a["token"]
    return CFG.get("IG_TOKEN", "")              # запасной (если один аккаунт в конфиге)

def ig_resolve(token):
    """Узнать ig_id и username по токену (graph.instagram.com/me)."""
    url = IG_GRAPH + "/me?fields=user_id,username&access_token=" + _q(token)
    req = urllib.request.Request(url, headers={"User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode() or "{}")
    return str(d.get("user_id") or d.get("id") or ""), d.get("username", "")

def ig_upsert_account(token):
    """Сохранить/обновить аккаунт по токену (узнаём ig_id и username сами)."""
    ig_id, username = ig_resolve(token)
    if not ig_id:
        raise RuntimeError("Токен не дал user_id — проверьте его")
    _supa("POST", "ig_accounts", "?on_conflict=company_id,ig_id",
          {"company_id": COMPANY_ID, "ig_id": ig_id, "username": username, "token": token})
    return {"ig_id": ig_id, "username": username}

def _ig_fetch_name_async(igsid, account_id):
    """В фоне узнать ник нового клиента и сохранить (чтобы webhook отвечал быстро)."""
    def run():
        try:
            tok = ig_token_for(account_id)
            if not tok:
                return
            url = IG_GRAPH + "/" + _q(str(igsid)) + "?fields=username,name&access_token=" + _q(tok)
            d = json.loads(urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "Shturval/1.0"}), timeout=15).read().decode())
            # сохраняем И имя, И @username: имя — для показа, username — для ссылки на профиль
            ig_save_name(igsid, d.get("name") or d.get("username") or "", username=d.get("username") or "")
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()

def ig_store_event(evt):
    """Разобрать webhook-событие Instagram и сохранить входящие сообщения в таблицу ig_inbox."""
    if not isinstance(evt, dict):
        return
    for entry in (evt.get("entry") or []):
        for m in (entry.get("messaging") or []):
            msg = m.get("message") or {}
            if not msg:
                continue
            if msg.get("is_echo"):
                # ИСХОДЯЩЕЕ от нас. sender=наш аккаунт, recipient=клиент. Если это НЕ эхо нашего бота
                # и не эхо нашей же отправки (по mid) — значит ответил оператор из приложения Instagram →
                # сохраняем как ответ человека (в т.ч. голосовые/фото), бот дальше молчит (передача человеку).
                acct = str((m.get("sender") or {}).get("id", ""))
                cust = str((m.get("recipient") or {}).get("id", ""))
                etext = msg.get("text", "")
                emid = msg.get("mid", "")
                has_media = bool(msg.get("attachments"))
                if _ig_mid_seen(emid):                       # наша же отправка / повтор вебхука → пропускаем
                    continue
                if cust and (etext or has_media) and not (etext and _igbot_is_own_echo(cust, etext)):
                    _ig_mark_mid(emid)
                    eraw = dict(m); eraw["by"] = "human"     # raw=m хранит attachments → голос/фото видны
                    _co = (ig_account_map().get(acct) or {}).get("company_id") or COMPANY_ID
                    _inbox_save("ig_inbox",
                                {"company_id": _co, "sender_id": acct, "recipient_id": cust,
                                 "mid": emid, "text": etext,
                                 "ts": int(m.get("timestamp") or time.time() * 1000),
                                 "direction": "out", "raw": eraw})
                continue
            sender = str((m.get("sender") or {}).get("id", ""))
            recipient = str((m.get("recipient") or {}).get("id", ""))  # наш аккаунт
            # чей это аккаунт — резолвим по recipient (нашей странице), а не берём COMPANY_ID
            # процесса вслепую: в нише один процесс может обслуживать несколько компаний.
            _co = (ig_account_map().get(recipient) or {}).get("company_id") or COMPANY_ID
            row = {"company_id": _co, "sender_id": sender, "recipient_id": recipient,
                   "mid": msg.get("mid", ""), "text": msg.get("text", ""),
                   "ts": int(m.get("timestamp") or 0), "direction": "in", "raw": m}
            _inbox_save("ig_inbox", row)
            if sender and sender not in _ig_names:   # новый клиент — узнаём ник в фоне
                _ig_fetch_name_async(sender, recipient)
            # ИИ-бот: если включён — Claude отвечает клиенту (в фоне, чтобы webhook был быстрым)
            if msg.get("text") and sender and recipient:
                threading.Thread(target=igbot_handle,
                                 args=(sender, recipient, msg.get("text", "")), daemon=True).start()

def _ig_err_msg(detail):
    """Человекочитаемое сообщение об ошибке из ответа Meta (а не голое «400 bad request»)."""
    try:
        e = (json.loads(detail).get("error") or {})
        m = e.get("error_user_msg") or e.get("message") or ""
        code = e.get("code")
        if m:
            return (("[%s] " % code) if code else "") + m
    except Exception:
        pass
    return (detail or "неизвестная ошибка")[:250]

def ig_send(recipient_id, text, from_account_id=None):
    """Отправить сообщение в Instagram. from_account_id = НАШ аккаунт (тот, на который писал клиент)."""
    token = ig_token_for(from_account_id) if from_account_id else CFG.get("IG_TOKEN", "")
    if not token:
        raise RuntimeError("Instagram пока не подключён (нет токена). Сначала настройте приложение Meta.")
    url = IG_GRAPH + "/me/messages?access_token=" + _q(token)
    def _post(payload):
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "Shturval/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode() or "{}")
    base = {"recipient": {"id": recipient_id}, "message": {"text": text}}
    try:
        return _post(base)                       # обычная отправка (окно 24 часа)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode()
        except Exception:
            pass
        # Вне 24 часов Instagram блокирует обычный ответ. Официальный режим «ответ живого
        # агента» (HUMAN_AGENT) продлевает окно до 7 дней — пробуем повтором.
        if e.code in (400, 403) and _re.search(r"24|outside|window|reengag|re-engag|allowed|human_agent", detail, _re.I):
            tagged = {"recipient": {"id": recipient_id}, "messaging_type": "MESSAGE_TAG",
                      "tag": "HUMAN_AGENT", "message": {"text": text}}
            try:
                return _post(tagged)              # окно до 7 дней
            except urllib.error.HTTPError as e2:
                d2 = ""
                try: d2 = e2.read().decode()
                except Exception: pass
                raise RuntimeError(_ig_err_msg(d2))
        raise RuntimeError(_ig_err_msg(detail))

# имена клиентов по их IGSID. Кэш в памяти + таблица ig_names (БЕЗ живых запросов в момент загрузки).
_ig_names = {}
_ig_users = {}          # igsid -> @username (для ссылки на профиль Instagram)
_ig_names_ts = 0
def ig_load_names():
    """Подгрузить имена и @username из БД в память; обновлять не чаще раза в 5 минут."""
    global _ig_names_ts
    if time.time() - _ig_names_ts < 300 and _ig_names:
        return
    try:
        off = 0
        sel = "igsid,name,username"          # пробуем с колонкой username
        while True:                          # БД отдаёт максимум 1000 строк — тянем постранично
            try:
                rows = _supa("GET", "ig_names",
                             "?company_id=eq.%s&select=%s&order=igsid&limit=1000&offset=%d"
                             % (_q(COMPANY_ID), sel, off)) or []
            except Exception:
                # колонки username ещё нет в таблице — читаем без неё (без ссылок на профиль)
                sel = "igsid,name"
                rows = _supa("GET", "ig_names",
                             "?company_id=eq.%s&select=%s&order=igsid&limit=1000&offset=%d"
                             % (_q(COMPANY_ID), sel, off)) or []
            for row in rows:
                gid = str(row.get("igsid"))
                _ig_names[gid] = row.get("name") or ""
                if row.get("username"):
                    _ig_users[gid] = row.get("username")
            if len(rows) < 1000:
                break
            off += 1000
        _ig_names_ts = time.time()
    except Exception:
        pass

def ig_customer_name(igsid, account_id=None):
    """Имя клиента из кэша/БД. НЕ делает живых запросов — загрузка списка должна быть быстрой."""
    ig_load_names()
    return _ig_names.get(str(igsid), "")

def ig_customer_username(igsid):
    """@username клиента (для ссылки на профиль), '' если неизвестен."""
    ig_load_names()
    return _ig_users.get(str(igsid), "")

def ig_save_name(igsid, name, username=None):
    gid = str(igsid)
    if name:
        _ig_names[gid] = name
    if username:
        _ig_users[gid] = username
    if not (name or username):
        return
    row = {"company_id": COMPANY_ID, "igsid": gid}
    if name:
        row["name"] = name
    if username:
        row["username"] = username
    try:
        _supa("POST", "ig_names", "?on_conflict=company_id,igsid", row)
    except Exception:
        # колонки username может не быть в таблице — сохраняем хотя бы имя
        if username and "username" in row:
            row.pop("username", None)
            if row.get("name"):
                try:
                    _supa("POST", "ig_names", "?on_conflict=company_id,igsid", row)
                except Exception:
                    pass

def _ig_atts(r):
    """Вложения сообщения (фото/видео/посты) из сырого webhook."""
    raw = r.get("raw") or {}
    out = []
    for a in ((raw.get("message") or {}).get("attachments") or []):
        t = a.get("type", "")
        url = (a.get("payload") or {}).get("url") or ""
        if url:
            out.append({"type": t, "url": url})
    return out

_ATT_LABEL = {"image": "📷 фото", "video": "🎬 видео", "audio": "🎤 голосовое",
              "share": "🔗 пост", "ig_reel": "🎬 reels", "story_mention": "📖 история",
              "story_reply": "📖 ответ на историю", "file": "📎 файл"}

def _ig_disp_text(r):
    """Текст для списка диалогов: сам текст, иначе пометка о вложении."""
    t = r.get("text") or ""
    if t:
        return t
    atts = _ig_atts(r)
    return _ATT_LABEL.get(atts[0]["type"], "📎 вложение") if atts else ""

def _ig_pair(r):
    """(наш аккаунт, клиент) из строки ig_inbox независимо от направления."""
    if r.get("direction") == "out":
        return str(r.get("sender_id")), str(r.get("recipient_id"))
    return str(r.get("recipient_id")), str(r.get("sender_id"))

def ig_rows(limit=1000):
    if not supa_on():
        return []
    try:
        return _supa("GET", "ig_inbox",
                     "?company_id=eq.%s&select=*&order=ts.desc,id.desc&limit=%d" % (_q(_req_company()), limit)) or []
    except Exception:
        return []

def _convos_view(view):
    """Список диалогов из SQL-вью: по одной ПОСЛЕДНЕЙ записи на клиента, ВСЕ диалоги —
    только компании ТЕКУЩЕГО залогиненного (не всего процесса — важно внутри ниши).
    Возвращает [] (пусто), список строк, либо None если вью недоступна (тогда откат на старый способ)."""
    if not supa_on():
        return []
    try:
        co = _req_company()
        out = []; off = 0
        while True:                                   # PostgREST отдаёт максимум 1000 строк — берём страницами
            page = _supa("GET", view,
                         "?company_id=eq.%s&order=ts.desc&limit=1000&offset=%d" % (_q(co), off)) or []
            out.extend(page)
            if len(page) < 1000 or off >= 40000:
                break
            off += 1000
        return out
    except Exception:
        return None

def _legacy_convo_rows(rows, pair_fn):
    """Запасной способ (если вью недоступна): последняя запись на диалог из уже загруженных строк."""
    seen = {}; out = []
    for r in rows:
        acc, cust = pair_fn(r)
        k = acc + "|" + cust
        if k in seen:
            continue
        seen[k] = 1
        out.append({"account": acc, "customer": cust, "text": r.get("text"),
                    "raw": r.get("raw"), "ts": r.get("ts"), "direction": r.get("direction")})
    return out

def _thread_rows(table, customer_id):
    """Все сообщения диалога с конкретным клиентом — адресный запрос (без лимита последних 1000),
    только компании текущего залогиненного."""
    if not supa_on():
        return []
    try:
        return _supa("GET", table,
                     "?company_id=eq.%s&or=(sender_id.eq.%s,recipient_id.eq.%s)&order=ts.desc&limit=1000&select=*"
                     % (_q(_req_company()), _q(str(customer_id)), _q(str(customer_id)))) or []
    except Exception:
        return []

def _build_ig_conversations():
    amap = ig_account_map()
    vrows = _convos_view("ig_convos_v")
    if vrows is None:
        vrows = _legacy_convo_rows(ig_rows(), _ig_pair)
    out = []
    for r in vrows:
        acc = str(r.get("account") or ""); cust = str(r.get("customer") or "")
        out.append({"account_id": acc, "customer_id": cust,
                    "account": (amap.get(acc) or {}).get("username", acc), "channel": "ig",
                    "last_text": _ig_disp_text(r), "last_ts": int(r.get("ts") or 0),
                    "last_dir": r.get("direction", "in"), "count": 0})
    out.sort(key=lambda c: c["last_ts"], reverse=True)
    for c in out:
        nm = ig_customer_name(c["customer_id"]) or c["customer_id"]
        c["customer"] = nm
        # username: из отдельной колонки, а если её нет — из имени, когда оно похоже на ник инстаграма
        uname = ig_customer_username(c["customer_id"])
        if not uname and _re.match(r"^[A-Za-z0-9._]{1,30}$", nm):
            uname = nm
        c["username"] = uname
        c["profile_url"] = ("https://instagram.com/" + uname) if uname else ""
    return out

def ig_conversations():
    """Список диалогов (кэш 5с, имена — из БД, без живых запросов → быстро)."""
    return cached("ig_convos", 5, _build_ig_conversations)

def ig_clients_base():
    """База клиентов, писавших в Instagram: имя, @username, ссылка на профиль,
    последнее сообщение и число сообщений. Один клиент = одна строка."""
    out = []
    for c in ig_conversations():
        out.append({"customer_id": c["customer_id"], "name": c.get("customer") or "",
                    "username": c.get("username") or "", "profile_url": c.get("profile_url") or "",
                    "account": c.get("account") or "", "last_ts": c.get("last_ts") or 0,
                    "count": c.get("count") or 0})
    return out

def ig_thread(account_id, customer_id):
    """Сообщения одного диалога по возрастанию времени (адресно, без лимита 1000)."""
    msgs = []
    for r in _thread_rows("ig_inbox", customer_id):
        acc, cust = _ig_pair(r)
        if acc == str(account_id) and cust == str(customer_id):
            ts = int(r.get("ts") or 0)
            msgs.append({"t": ("out" if r.get("direction") == "out" else "in"),
                         "x": r.get("text", ""), "ts": ts, "att": _ig_atts(r),
                         "tm": time.strftime("%d.%m %H:%M", time.localtime(ts / 1000)) if ts > 1e12
                               else (time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts else "")})
    msgs.sort(key=lambda m: m["ts"])
    return {"msgs": msgs, "customer": ig_customer_name(customer_id, account_id) or customer_id}

def ig_reply(account_id, customer_id, text, by="human"):
    """Ответить клиенту с нужного аккаунта и сохранить в историю.
    by='human' (ручной ответ оператора) → ИИ-бот делает паузу в этом диалоге."""
    resp = ig_send(customer_id, text, account_id) or {}
    mid = str((resp or {}).get("message_id", "") or "")
    _ig_mark_mid(mid)
    _co = (ig_account_map().get(str(account_id)) or {}).get("company_id") or COMPANY_ID
    try:
        _supa("POST", "ig_inbox", "",
              {"company_id": _co, "sender_id": str(account_id),
               "recipient_id": str(customer_id), "text": text, "mid": mid,
               "ts": int(time.time() * 1000), "direction": "out", "raw": {"by": by}})
    except Exception:
        pass

# ====== Instagram: медиа (входящие фото/аудио через прокси; исходящие голосовые/файлы) ======
# У WhatsApp медиа идёт через /api/wa/media (прокси + перекодировка). У Instagram раньше
# вложения показывались по «сырой» CDN-ссылке (payload.url) — браузер их не тянет (CORS/срок).
# Тут: скачиваем на сервере и отдаём фронту (как у WA), а для отправки — публичная ссылка,
# которую Meta сама скачивает.
IG_MEDIA_HOSTS = ("cdninstagram.com", "fbcdn.net", "fbsbx.com", "lookaside", "scontent", "instagram.com")

def _ig_host_ok(url):
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return False
    return bool(host) and any(h in host for h in IG_MEDIA_HOSTS)

def ig_media_type(mime):
    """Свести MIME-тип к типу вложения Instagram."""
    m = (mime or "").lower()
    if m.startswith("image/"):
        return "image"
    if m.startswith("video/"):
        return "video"
    if m.startswith("audio/"):
        return "audio"
    return "file"

def ig_media_download(url, account_id=None):
    """Скачать вложение Instagram по CDN-ссылке (сервер её видит, браузер — нет).
    Возвращает (байты, mime). Голосовые перекодируем в MP3 для всех браузеров."""
    if not url or not _ig_host_ok(url):
        raise RuntimeError("недопустимая ссылка медиа")
    hdr = {"User-Agent": "Shturval/1.0"}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60) as r:
            data = r.read(); mime = r.headers.get("Content-Type", "application/octet-stream")
    except Exception:
        # некоторым ссылкам нужен токен аккаунта
        token = ig_token_for(account_id) if account_id else CFG.get("IG_TOKEN", "")
        u2 = url + (("&" if "?" in url else "?") + "access_token=" + _q(token)) if token else url
        with urllib.request.urlopen(urllib.request.Request(u2, headers=hdr), timeout=60) as r:
            data = r.read(); mime = r.headers.get("Content-Type", "application/octet-stream")
    low = (mime or "").lower()
    if low.startswith("audio/") and not low.startswith("audio/mpeg") and "mp3" not in low:
        mp3, m2 = wa_audio_to_mp3(data)
        if m2:
            return mp3, m2
    return data, mime

def ig_send_media(recipient_id, media_url, mtype="image", from_account_id=None):
    """Отправить медиа-вложение в Instagram по публичной ссылке (Meta сама её скачивает).
    Вне 24ч, как и текст, повторяем с тегом HUMAN_AGENT (официальный режим живого агента, окно до 7 дней)."""
    token = ig_token_for(from_account_id) if from_account_id else CFG.get("IG_TOKEN", "")
    if not token:
        raise RuntimeError("Instagram пока не подключён (нет токена).")
    url = IG_GRAPH + "/me/messages?access_token=" + _q(token)
    attach = {"type": mtype, "payload": {"url": media_url, "is_reusable": False}}
    def _post(payload):
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "Shturval/1.0"})
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode() or "{}")
    base = {"recipient": {"id": recipient_id}, "message": {"attachment": attach}}
    try:
        return _post(base)                       # обычная отправка (окно 24 часа)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode()
        except Exception:
            pass
        if e.code in (400, 403) and _re.search(r"24|outside|window|reengag|re-engag|allowed|human_agent", detail, _re.I):
            tagged = {"recipient": {"id": recipient_id}, "messaging_type": "MESSAGE_TAG",
                      "tag": "HUMAN_AGENT", "message": {"attachment": attach}}
            try:
                return _post(tagged)              # окно до 7 дней
            except urllib.error.HTTPError as e2:
                d2 = ""
                try: d2 = e2.read().decode()
                except Exception: pass
                raise RuntimeError(_ig_err_msg(d2))
        raise RuntimeError(_ig_err_msg(detail))

# исходящие медиа держим в памяти под случайным токеном — Meta скачивает их по публичной ссылке,
# и фронт проигрывает отправленное голосовое из этого же хранилища.
_ig_outmedia = {}   # token -> (bytes, mime, ts)
_IG_OUTMEDIA_MAX_BYTES = 12 * 1024 * 1024   # потолок кэша исходящих медиа (файлы живут максимум час)
def _ig_outmedia_put(data, mime):
    tok = hashlib.sha256(os.urandom(24)).hexdigest()[:32]
    now = time.time()
    _ig_outmedia[tok] = (data, mime, now)
    # 1) убираем протухшие (старше 1 часа) — Meta и фронт их давно скачали
    for k in [k for k, v in list(_ig_outmedia.items()) if now - v[2] > 3600]:
        _ig_outmedia.pop(k, None)
    # 2) держим лимит по ОБЪЁМУ, а не по числу файлов: 200 записей могли весить
    #    сотни мегабайт (видео до 25 МБ каждое) и съедали всю память Render.
    #    Свежие (<2 мин) не трогаем — Meta должна успеть их скачать.
    _cap_bytes(_ig_outmedia, _IG_OUTMEDIA_MAX_BYTES, ts_of=lambda v: v[2], keep_newer=120)
    return tok

def ig_reply_media(account_id, customer_id, media_url, mtype, mime="", by="human"):
    """Оператор отправил клиенту медиа в Instagram: отправить и сохранить в историю (чтобы отрисовалось)."""
    resp = ig_send_media(customer_id, media_url, mtype, account_id) or {}
    _mid = str((resp or {}).get("message_id", "") or "")
    _ig_mark_mid(_mid)
    _co = (ig_account_map().get(str(account_id)) or {}).get("company_id") or COMPANY_ID
    try:
        _supa("POST", "ig_inbox", "",
              {"company_id": _co, "sender_id": str(account_id),
               "recipient_id": str(customer_id), "text": "", "mid": _mid,
               "ts": int(time.time() * 1000), "direction": "out",
               "raw": {"by": by, "message": {"attachments": [
                   {"type": mtype, "payload": {"url": media_url}}]}}})
    except Exception:
        pass
    return resp

# ====== ИИ-БОТ Instagram (Claude отвечает клиентам автоматически) ======
IGBOT_DEFAULT_PROMPT = (
    "Ты — дружелюбный консультант интернет-магазина «Бизмарт» (Бишкек, Кыргызстан). "
    "Отвечай клиентам в Instagram коротко, тепло и по делу, на языке клиента (русский или кыргызский). "
    "Магазин продаёт женскую, мужскую и детскую одежду, обувь, косметику и товары для дома. "
    "Помогай: подскажи режим работы, как сделать заказ, общую информацию о товарах. "
    "Если точно не знаешь (наличие конкретного товара, размер, цена, бронь, доставка по адресу) — "
    "НЕ выдумывай: вежливо скажи, что уточнишь у коллег, и попроси оставить номер телефона. "
    "Не обещай скидок и условий, которых не знаешь. Пиши кратко — 1–3 предложения, без формальностей."
)

# Правила языка ВСЕГДА добавляются к промпту (нельзя случайно потерять при переписывании правил).
# Гарантируют грамотный кыргызский (сингармонизм, аффиксы) и живой человеческий тон.
IGBOT_LANG_RULES = (
    "\n\n=== ЯЗЫК И ТОН (соблюдай строго) ===\n"
    "• Отвечай на ЯЗЫКЕ КЛИЕНТА: написал по-русски → отвечай по-русски; по-кыргызски → по-кыргызски; "
    "вперемешку → как ему удобнее. Никогда не переключай язык сам.\n"
    "• КЫРГЫЗСКИЙ — пиши ГРАМОТНО, соблюдай сингармонизм (гармонию гласных) в аффиксах:\n"
    "   — мн. число/падежи подбирай по последней гласной основы: -лар/-лер/-лор/-лөр, -дар/-дер/-дор/-дөр, "
    "-тар/-тер/-тор/-төр (китеп→китептер, бассейн→бассейндер, баа→баалар, көйнөк→көйнөктөр).\n"
    "   — «есть/в наличии» = «бар», «нет» = «жок», «цена» = «баасы», «сколько» = «канча», «заказ» = «заказ/буйрутма».\n"
    "   — вежливое обращение: «Саламатсызбы!», «Кош келиңиз!», «рахмат», на «Сиз».\n"
    "   — НЕ калькируй с русского дословно, пиши как живой бишкекский продавец-кыргыз.\n"
    "• Без канцелярита и роботных фраз. Тепло, коротко, по-человечески — как живой консультант в директе.\n"
    "• Эмодзи — уместно и редко (1, максимум 2 на сообщение), не в каждой строке."
)

# Если в настройках lang='ru' — отвечаем ТОЛЬКО на русском (для продающего бота WhatsApp).
IGBOT_RU_RULES = (
    "\n\n=== ЯЗЫК И ТОН (соблюдай строго) ===\n"
    "• Отвечай ВСЕГДА ТОЛЬКО на русском языке, даже если клиент пишет на кыргызском, "
    "английском или другом языке. Никогда не переходи на другой язык.\n"
    "• Без канцелярита и роботных фраз. Тепло, коротко, по-человечески — как живой продавец.\n"
    "• Эмодзи — уместно и редко (максимум 1 на сообщение)."
)

def _igbot_defaults():
    return {"enabled": False, "prompt": IGBOT_DEFAULT_PROMPT, "model": CFG.get("ANTHROPIC_MODEL"),
            "handoff_hours": 6, "kb": "", "teach": "", "sources": [], "learn_every_days": 0,
            "learn_last": 0, "learn_next": 0, "lang": "client",
            # WhatsApp: бот отвечает не сразу, а только если человек не ответил wa_fallback_min минут
            "wa_fallback": True, "wa_fallback_min": 60}

def _hhours(v, default=6):
    """Пауза после ответа человека (часов). Явный 0 — ДОПУСТИМ (бот отвечает всегда).
    Раньше «0 or 6» превращал 0 обратно в 6 — из-за этого нельзя было выключить паузу."""
    if v is None or v == "":
        return default
    try:
        return max(0, int(_num(v)))
    except Exception:
        return default

def _igbot_get():
    s = kv_load("igbot_settings") or {}
    return {"enabled": bool(s.get("enabled")), "prompt": s.get("prompt") or IGBOT_DEFAULT_PROMPT,
            "model": s.get("model") or CFG.get("ANTHROPIC_MODEL"),
            "handoff_hours": _hhours(s.get("handoff_hours")),
            "handoff_min": _hhours(s.get("handoff_min"), 5),
            "kb": s.get("kb") or "",
            "teach": s.get("teach") or "",
            "sources": s.get("sources") or [],
            "learn_every_days": int(s.get("learn_every_days") or 0),
            "learn_last": int(s.get("learn_last") or 0),
            "learn_next": int(s.get("learn_next") or 0),
            "lang": s.get("lang") or "client",
            "wa_fallback": bool(s.get("wa_fallback", True)),
            "wa_fallback_min": int(s.get("wa_fallback_min") or 60)}

def _igbot_set(patch):
    cur = _igbot_get()
    for k in ("enabled", "prompt", "model", "handoff_hours", "handoff_min", "kb", "teach", "sources",
              "learn_every_days", "learn_last", "learn_next", "lang",
              "wa_fallback", "wa_fallback_min"):
        if k in patch:
            cur[k] = patch[k]
    cur["enabled"] = bool(cur["enabled"])
    cur["handoff_hours"] = _hhours(cur.get("handoff_hours"))
    cur["handoff_min"] = _hhours(cur.get("handoff_min"), 5)
    cur["wa_fallback"] = bool(cur.get("wa_fallback"))
    cur["wa_fallback_min"] = max(5, int(_num(cur.get("wa_fallback_min")) or 60))
    cur["learn_every_days"] = int(_num(cur.get("learn_every_days")) or 0)
    if not isinstance(cur.get("sources"), list):
        cur["sources"] = []
    kv_save("igbot_settings", cur)
    return cur

# ===== Журнал ошибок и статистика бота =====
def _igbot_log_error(stage, msg):
    """Записать ошибку бота в журнал (последние 40), чтобы показать в пульте."""
    try:
        log = kv_load("igbot_errors") or []
        if not isinstance(log, list):
            log = []
        log.insert(0, {"t": int(time.time()), "stage": stage, "msg": (str(msg) or "")[:300]})
        kv_save("igbot_errors", log[:40])
    except Exception:
        pass

def _igbot_bump(field):
    """Счётчики статистики: replies (ответов бота), handoffs (передач человеку)."""
    try:
        st = kv_load("igbot_stats") or {}
        st[field] = int(st.get(field) or 0) + 1
        st["last_" + field] = int(time.time())
        kv_save("igbot_stats", st)
    except Exception:
        pass

# Товары для бота: тёплый кэш 1С, иначе — ПОСТОЯННАЯ резервная копия каталога из БД (catalog_v1).
# Так бот ВСЕГДА знает ассортимент и цены, даже когда 1С недоступна.
_igbot_goods_cache = {"goods": None, "t": 0.0}
def _igbot_goods():
    live = (_goods or {}).get("goods")
    if live:
        return live
    now = time.time()
    if _igbot_goods_cache["goods"] is not None and now - _igbot_goods_cache["t"] < 600:
        return _igbot_goods_cache["goods"]
    try:
        b = _load_catalog_backup()        # быстрый чтение из БД + распаковка, кэшируем на 10 мин
    except Exception:
        b = None
    g = (b or {}).get("goods") or None
    _igbot_goods_cache["goods"] = g
    _igbot_goods_cache["t"] = now
    return g

def _igbot_history(account, customer, n=12):
    """Последние сообщения диалога с клиентом (по возрастанию времени)."""
    if not supa_on():
        return []
    try:
        rows = _supa("GET", "ig_inbox",
                     "?company_id=eq.%s&or=(sender_id.eq.%s,recipient_id.eq.%s)&order=ts.desc&limit=%d&select=text,direction,raw,ts"
                     % (_q(COMPANY_ID), _q(str(customer)), _q(str(customer)), int(n))) or []
        return list(reversed(rows))
    except Exception:
        return []

def igbot_find_products(text, limit=15):
    """Поиск реальных товаров в каталоге 1С по словам из сообщения клиента (наличие+цена).
    Это «синхронизация с Товарами». ВАЖНО: берём только УЖЕ загруженный кэш каталога —
    НЕ дёргаем 1С во время ответа (иначе ответ клиенту завис бы на тяжёлом каталоге).
    Когда 1С лежит — берём товары из ПОСТОЯННОЙ резервной копии в БД (бот всегда знает ассортимент)."""
    goods = _igbot_goods()
    if not goods:
        return []
    words = [w for w in re.findall(r"[а-яёa-z0-9]+", (text or "").lower()) if len(w) >= 4]
    if not words:
        return []
    stems = set()
    for w in words:
        stems.add(w)
        if len(w) >= 5: stems.add(w[:-1])     # бассейны → бассейн
        if len(w) >= 6: stems.add(w[:-2])
    found = []
    for g in goods:
        title = (g.get("TITLE") or "").lower()
        if title and any(s in title for s in stems):
            found.append(g)
            if len(found) >= limit * 4:
                break
    # сначала то, что в наличии, затем по убыванию остатка
    found.sort(key=lambda g: (0 if _num(g.get("QUANTITY")) > 0 else 1, -_num(g.get("QUANTITY"))))
    out = []
    for g in found[:limit]:
        out.append({"name": (g.get("TITLE") or "").strip(),
                    "price": round(_num(g.get("PRICE"))), "qty": int(_num(g.get("QUANTITY")))})
    return out

def _igbot_generate(history, settings):
    key = CFG.get("ANTHROPIC_API_KEY", "")
    if not key:
        return None
    msgs = []
    for r in history[-10:]:
        txt = (r.get("text") or "").strip()
        if not txt:
            continue
        msgs.append({"role": "user" if r.get("direction") == "in" else "assistant", "content": txt})
    # схлопнуть подряд идущие одинаковые роли (Anthropic требует чередование)
    merged = []
    for m in msgs:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n" + m["content"]
        else:
            merged.append(dict(m))
    if not merged or merged[-1]["role"] != "user":
        return None
    system = settings["prompt"] + (IGBOT_RU_RULES if settings.get("lang") == "ru" else IGBOT_LANG_RULES)
    if settings.get("teach"):
        system += ("\n\n=== ГЛАВНЫЕ УКАЗАНИЯ ВЛАДЕЛЬЦА (это приказы — выполняй в ПЕРВУЮ очередь, они важнее "
                   "базы знаний и всего остального; если тут сказано отвечать определённым образом — отвечай "
                   "именно так) ===\n" + settings["teach"])
    if settings.get("kb"):
        system += ("\n\n=== ЗНАНИЯ ИЗ ПРОШЛЫХ ПЕРЕПИСОК (реальные товары, цены, ответы, политика — "
                   "опирайся на них; если тут есть цена/факт — отвечай уверенно) ===\n" + settings["kb"])
    # Знания из прикреплённых ссылок (видео/посты Instagram — описания товаров/акций)
    srcs = [s for s in (settings.get("sources") or []) if (s.get("text") or "").strip()]
    if srcs:
        sblock = "\n\n".join("• %s\n%s" % ((s.get("title") or s.get("url") or "пост"),
                                           (s.get("text") or "").strip()[:1500]) for s in srcs)
        system += ("\n\n=== ЗНАНИЯ ИЗ ВИДЕО/ПОСТОВ INSTAGRAM (описания товаров и акций — используй их) ===\n" + sblock)
    # ЖИВАЯ СИНХРОНИЗАЦИЯ С ТОВАРАМИ 1С — товары по запросу клиента (наличие + цена)
    try:
        prods = igbot_find_products(merged[-1]["content"])
    except Exception:
        prods = []
    if prods:
        plist = "\n".join("• %s — %s сом — %s" % (
            p["name"], p["price"], ("в наличии: %d шт" % p["qty"] if p["qty"] > 0 else "под заказ"))
            for p in prods)
        system += ("\n\n=== ТОВАРЫ ИЗ КАТАЛОГА (1С, по запросу клиента — РЕАЛЬНЫЕ наличие и цены, "
                   "называй их уверенно, предлагай конкретные позиции) ===\n" + plist)
    # С какой рекламы пришёл клиент (Click-to-WhatsApp) — сразу ведём по этому товару, НЕ переспрашиваем
    try:
        ref = wa_referral_info(history)
    except Exception:
        ref = None
    if ref:
        note = "\n\n=== ОТКУДА ПРИШЁЛ КЛИЕНТ (реклама) ===\n"
        if ref.get("product"):
            note += ("Клиент пришёл с рекламы про «%s». НЕ спрашивай, что ему нужно — ты уже знаешь. "
                     "Сразу веди разговор про %s: предложи подходящую модель, цену и помоги оформить.\n"
                     % (ref["product"], ref["product"].lower()))
        note += "Текст объявления: " + (ref.get("body") or ref.get("headline") or "")[:300]
        system += note
    body = json.dumps({"model": settings["model"], "max_tokens": 400,
                       "system": system, "messages": merged}).encode("utf-8")
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01",
        "content-type": "application/json", "User-Agent": "Shturval/1.0"})
    # Повторяем при ВРЕМЕННЫХ ошибках Claude (перегрузка 529, лимит 429, 500/502/503) —
    # иначе бот молча роняет сообщение клиента и больше не отвечает. Запрос идёт в фоне,
    # поэтому небольшая задержка на повторы не мешает вебхуку.
    last_err = None
    for attempt in range(4):
        try:
            req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
                "x-api-key": key, "anthropic-version": "2023-06-01",
                "content-type": "application/json", "User-Agent": "Shturval/1.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                resp = json.loads(r.read().decode("utf-8"))
            return "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
        except urllib.error.HTTPError as e:
            try: detail = e.read().decode()[:200]
            except Exception: detail = str(e)
            last_err = "HTTP %s: %s" % (e.code, detail)
            if e.code in (429, 500, 502, 503, 529) and attempt < 3:
                time.sleep(1.5 * (attempt + 1)); continue
            break
        except Exception as e:
            last_err = str(e)
            if attempt < 3:
                time.sleep(1.5 * (attempt + 1)); continue
            break
    _igbot_log_error("Ответ Claude", last_err or "нет ответа")
    return None

_ig_sent_mids = {}   # mid нашей отправки / обработанного эха -> ts (защита от дублей эха)
def _ig_mark_mid(mid):
    if not mid:
        return
    now = time.time()
    _ig_sent_mids[str(mid)] = now
    if len(_ig_sent_mids) > 4000:            # чистим старьё, чтобы не рос бесконечно
        for k, t in list(_ig_sent_mids.items()):
            if now - t > 1800:
                _ig_sent_mids.pop(k, None)
def _ig_mid_seen(mid):
    return bool(mid) and str(mid) in _ig_sent_mids
_bot_sent = {}   # (customer, text) -> ts: что бот отправлял (чтобы отличить эхо бота от ответа человека)
def _igbot_mark_sent(customer, text):
    now = time.time()
    _bot_sent[(str(customer), (text or "").strip())] = now
    for k, t in list(_bot_sent.items()):   # чистим старше 10 мин
        if now - t > 600:
            _bot_sent.pop(k, None)

def _igbot_is_own_echo(customer, text):
    return (str(customer), (text or "").strip()) in _bot_sent

def igbot_handle(sender, recipient, text):
    """Сгенерировать и отправить ответ ИИ клиенту. sender = клиент, recipient = наш аккаунт.
    Молчит, если бот выключен ИЛИ в диалоге УЖЕ отвечал человек-оператор (передача человеку — навсегда
    для этого диалога: менеджер ответил хоть раз → бот больше не вмешивается)."""
    try:
        s = _igbot_get()
        if not s["enabled"] or not (CFG.get("ANTHROPIC_API_KEY") and supa_on()):
            return
        hist = _igbot_history(recipient, sender, 40)
        # передача человеку ПО ВРЕМЕНИ: бот молчит, только если ЖИВОЙ оператор отвечал НЕДАВНО
        # (в пределах handoff_hours). Если человек давно не отвечал, а клиент написал снова —
        # бот опять ведёт диалог (раньше он замолкал НАВСЕГДА после единственного ответа менеджера).
        hm = _hhours(s.get("handoff_min"), 5)
        cutoff = (time.time() - hm * 60) * 1000
        for r in hist:
            if (r.get("direction") == "out" and (r.get("raw") or {}).get("by") == "human"
                    and int(_num(r.get("ts")) or 0) >= cutoff):
                _igbot_bump("handoffs")
                return
        reply = _igbot_generate(hist, s)
        if not reply:
            return
        _igbot_mark_sent(sender, reply)
        try:
            ig_send(sender, reply, recipient)
        except Exception as e:
            _igbot_log_error("Отправка в Instagram", str(e))
            return
        _igbot_bump("replies")
        _co = (ig_account_map().get(str(recipient)) or {}).get("company_id") or COMPANY_ID
        try:
            _supa("POST", "ig_inbox", "",
                  {"company_id": _co, "sender_id": str(recipient), "recipient_id": str(sender),
                   "text": reply, "ts": int(time.time() * 1000), "direction": "out", "raw": {"by": "bot"}})
        except Exception:
            pass
    except Exception as e:
        _igbot_log_error("Обработка сообщения", str(e))

def igbot_learn(limit_msgs=2000):
    """Проанализировать прошлые переписки и собрать БАЗУ ЗНАНИЙ (товары, цены, частые ответы,
    политика) через Claude — подключается к боту как справочник для точных ответов."""
    if not (CFG.get("ANTHROPIC_API_KEY") and supa_on()):
        return {"ok": False, "error": "Нет ключа Claude или базы данных"}
    try:
        rows = _supa("GET", "ig_inbox", "?company_id=eq.%s&order=ts.desc&limit=%d&select=text,direction"
                     % (_q(COMPANY_ID), int(limit_msgs))) or []
    except Exception as e:
        return {"ok": False, "error": str(e)}
    rows = list(reversed(rows))
    lines = []
    for r in rows:
        t = (r.get("text") or "").strip()
        if not t or t.startswith(("📷", "🎬", "📎")):
            continue
        lines.append(("Клиент: " if r.get("direction") == "in" else "Магазин: ") + t)
    transcript = "\n".join(lines)
    if len(transcript) > 70000:
        transcript = transcript[-70000:]
    if not transcript.strip():
        return {"ok": False, "error": "Нет переписок для анализа"}
    instr = (
        "Ниже — реальные переписки магазина BIZMART (Бишкек) с клиентами в Instagram. "
        "Извлеки компактный СПРАВОЧНИК для бота-консультанта. Разделы:\n"
        "1) ТОВАРЫ И ЦЕНЫ — конкретные товары и реально названные цены (с валютой, как в переписках).\n"
        "2) ЧАСТЫЕ ВОПРОСЫ → ЛУЧШИЕ ОТВЕТЫ (доставка, оплата, размеры, наличие, бронь, возврат, гарантия).\n"
        "3) ПОЛИТИКА И ФАКТЫ (доставка, оплата, бонусы, приложение, часы, адрес).\n"
        "4) ВОЗРАЖЕНИЯ и как магазин их закрывает.\n"
        "Только факты из переписок, НЕ выдумывай. По-русски, кратко, списками. Это пойдёт в подсказку боту.\n\n"
        "ПЕРЕПИСКИ:\n" + transcript)
    body = json.dumps({"model": "claude-sonnet-4-6", "max_tokens": 3500,
                       "messages": [{"role": "user", "content": instr}]}).encode("utf-8")
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": CFG.get("ANTHROPIC_API_KEY", ""), "anthropic-version": "2023-06-01",
        "content-type": "application/json", "User-Agent": "Shturval/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            resp = json.loads(r.read().decode("utf-8"))
        kb = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": "Claude: " + e.read().decode()[:200]}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if not kb:
        _igbot_log_error("Обучение", "Пустой ответ анализа")
        return {"ok": False, "error": "Пустой ответ анализа"}
    now = int(time.time())
    s = _igbot_get()
    nxt = (now + s["learn_every_days"] * 86400) if s.get("learn_every_days") else 0
    _igbot_set({"kb": kb, "learn_last": now, "learn_next": nxt})
    return {"ok": True, "kb_len": len(kb), "msgs_analyzed": len(lines)}

# ===== Видео/посты Instagram как источник знаний =====
def _ig_shortcode(url):
    """Достать shortcode из ссылки вида instagram.com/reel/XXXX/ или /p/XXXX/."""
    m = re.search(r"instagram\.com/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else ""

def igbot_fetch_source(url):
    """По ссылке на наш пост/Reels Instagram вытащить ОПИСАНИЕ (caption) → в базу знаний бота.
    Бот не «смотрит» видео, но использует текст описания (товары, цены, акции)."""
    url = (url or "").strip()
    if not url:
        return {"ok": False, "error": "Пустая ссылка"}
    code = _ig_shortcode(url)
    title, text = "", ""
    # 1) наш пост в кабинете — берём caption через Graph API (надёжно для своих постов)
    if code and ads_on():
        try:
            iid = ads_ig_id()
            if iid:
                d = _ads_req("GET", str(iid) + "/media",
                             {"fields": "caption,permalink,media_type,timestamp", "limit": 200})
                for m in (d.get("data") or []):
                    if code and code in (m.get("permalink") or ""):
                        text = (m.get("caption") or "").strip()
                        title = "%s · %s" % (m.get("media_type") or "пост", (m.get("timestamp") or "")[:10])
                        break
        except Exception as e:
            _igbot_log_error("Источник (Graph)", str(e))
    # 2) запасной путь — публичное oEmbed-описание страницы
    if not text:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Shturval bot)"})
            with urllib.request.urlopen(req, timeout=15) as r:
                html = r.read(200000).decode("utf-8", "ignore")
            m = re.search(r'<meta\s+property="og:description"\s+content="([^"]*)"', html)
            if m:
                text = re.sub(r"&quot;", '"', re.sub(r"&#039;", "'", m.group(1))).strip()
        except Exception as e:
            _igbot_log_error("Источник (страница)", str(e))
    if not text:
        return {"ok": False, "error": "Не удалось получить описание поста. Это ваш пост? Можно вставить текст вручную."}
    s = _igbot_get()
    srcs = [x for x in (s.get("sources") or []) if x.get("url") != url]
    srcs.insert(0, {"url": url, "title": title or "Пост Instagram", "text": text[:2000], "added": int(time.time())})
    _igbot_set({"sources": srcs[:30]})
    return {"ok": True, "title": title, "text": text[:400], "count": len(srcs[:30])}

def igbot_source_del(url):
    s = _igbot_get()
    srcs = [x for x in (s.get("sources") or []) if x.get("url") != (url or "")]
    _igbot_set({"sources": srcs})
    return {"ok": True, "count": len(srcs)}

# ====== BIZMART АВТОПОСТИНГ (Instagram @bizmart_kg + Telegram) ======
# Очередь хранится в Supabase (bizmart_post_queue).
# Публикация через Facebook Graph API (graph.facebook.com) — Business account через Page Token.
# Telegram — через Bot API (если TG_BOT_TOKEN задан).

def biz_default_ig_id():
    """ig_id аккаунта автопостинга — только из таблицы ig_accounts (BIZ_IG_USERNAME).
    Никаких захардкоженных id: раньше тут была константа с номером, которого нет
    ни в одном аккаунте, и публикация уходила «в пустоту»."""
    want = (CFG.get("BIZ_IG_USERNAME") or "bizmart_man").lower()
    try:
        rows = _supa("GET", "ig_accounts", "?select=ig_id,username&company_id=eq.%s" % COMPANY_ID) or []
        for r in rows:
            if (r.get("username") or "").lower() == want:
                return r.get("ig_id") or ""
        print("[bizmart] аккаунт @%s не найден в ig_accounts" % want)
    except Exception as e:
        print("[bizmart] не удалось взять ig_id из ig_accounts: %s" % e)
    return ""

def _biz_ig_token(ig_id=None):
    """Токен для публикации: сначала из ig_accounts (Instagram Login), потом из env."""
    tok = ig_token_for(ig_id or biz_default_ig_id())
    return tok if tok else CFG.get("IG_TOKEN_BIZMART_KG", "")

def _biz_ig_req(method, path, params=None, body=None, ig_id=None):
    """Запрос к Instagram Graph API для @bizmart_kg."""
    token = _biz_ig_token(ig_id)
    qs = urllib.parse.urlencode({**(params or {}), "access_token": token})
    url = IG_GRAPH + path + ("?" + qs if qs else "")
    data = json.dumps(body, ensure_ascii=False).encode() if body else None
    headers = {"Content-Type": "application/json", "User-Agent": "Shturval/1.0"}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())

def _biz_ig_poll_status(creation_id, max_wait=120):
    """Ждать пока медиа-контейнер будет готов (status_code=FINISHED)."""
    deadline = time.time() + max_wait
    while time.time() < deadline:
        r = _biz_ig_req("GET", "/%s" % creation_id, {"fields": "status_code"})
        sc = r.get("status_code", "")
        if sc == "FINISHED":
            return True
        if sc == "ERROR":
            raise Exception("Instagram вернул ERROR при обработке медиа")
        time.sleep(5)
    raise Exception("Таймаут ожидания обработки медиа Instagram")

def biz_ig_publish(row):
    """Опубликовать один пост из очереди в @bizmart_kg.
    row: dict из bizmart_post_queue (media_type, media_url, cover_url, caption).
    Возвращает Instagram media_id при успехе."""
    mtype = (row.get("media_type") or "PHOTO").upper()
    caption = row.get("caption") or ""
    media_url = row.get("media_url") or ""
    cover_url = row.get("cover_url") or ""
    ig_id = row.get("ig_account_id") or biz_default_ig_id()

    if mtype == "PHOTO":
        body = {"image_url": media_url, "caption": caption}
        r = _biz_ig_req("POST", "/%s/media" % ig_id, body=body)
        cid = r.get("id") or r.get("creation_id")
        if not cid:
            raise Exception("Нет creation_id: %s" % r)
        _biz_ig_poll_status(cid)
        pub = _biz_ig_req("POST", "/%s/media_publish" % ig_id, body={"creation_id": cid})
        return pub.get("id")

    elif mtype == "REELS":
        body = {"media_type": "REELS", "video_url": media_url, "caption": caption}
        if cover_url:
            body["cover_url"] = cover_url
        r = _biz_ig_req("POST", "/%s/media" % ig_id, body=body)
        cid = r.get("id") or r.get("creation_id")
        if not cid:
            raise Exception("Нет creation_id: %s" % r)
        # Reels обрабатываются дольше
        _biz_ig_poll_status(cid, max_wait=300)
        pub = _biz_ig_req("POST", "/%s/media_publish" % ig_id, body={"creation_id": cid})
        return pub.get("id")

    elif mtype == "STORY":
        body = {"media_type": "STORIES", "image_url": media_url}
        r = _biz_ig_req("POST", "/%s/media" % ig_id, body=body)
        cid = r.get("id") or r.get("creation_id")
        if not cid:
            raise Exception("Нет creation_id: %s" % r)
        _biz_ig_poll_status(cid)
        pub = _biz_ig_req("POST", "/%s/media_publish" % ig_id, body={"creation_id": cid})
        return pub.get("id")

    elif mtype == "CAROUSEL":
        # media_url содержит URL через запятую (до 10 фото)
        urls = [u.strip() for u in media_url.split(",") if u.strip()]
        child_ids = []
        for u in urls[:10]:
            r = _biz_ig_req("POST", "/%s/media" % ig_id,
                            body={"image_url": u, "is_carousel_item": True})
            cid = r.get("id") or r.get("creation_id")
            if cid:
                child_ids.append(cid)
        if not child_ids:
            raise Exception("Не удалось создать элементы карусели")
        r = _biz_ig_req("POST", "/%s/media" % ig_id,
                        body={"media_type": "CAROUSEL", "children": ",".join(child_ids),
                              "caption": caption})
        cid = r.get("id") or r.get("creation_id")
        if not cid:
            raise Exception("Нет creation_id карусели: %s" % r)
        _biz_ig_poll_status(cid)
        pub = _biz_ig_req("POST", "/%s/media_publish" % ig_id, body={"creation_id": cid})
        return pub.get("id")

    else:
        raise Exception("Неизвестный тип медиа: %s" % mtype)

def _biz_tg_post(row, ig_media_id=None):
    """Отправить пост в Telegram-канал Бизмарта (если TG_BOT_TOKEN задан)."""
    bot_token = CFG.get("TG_BOT_TOKEN", "")
    channel = CFG.get("TG_CHANNEL_BIZMART", "")
    if not bot_token or not channel:
        return
    mtype = (row.get("media_type") or "PHOTO").upper()
    caption = row.get("caption") or ""
    media_url = row.get("media_url") or ""
    try:
        if mtype in ("PHOTO", "STORY"):
            body = {"chat_id": channel, "photo": media_url, "caption": caption[:1024]}
            endpoint = "sendPhoto"
        elif mtype == "REELS":
            body = {"chat_id": channel, "video": media_url, "caption": caption[:1024]}
            endpoint = "sendVideo"
        else:
            body = {"chat_id": channel, "text": caption[:4096]}
            endpoint = "sendMessage"
        url = "https://api.telegram.org/bot%s/%s" % (bot_token, endpoint)
        data = json.dumps(body, ensure_ascii=False).encode()
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        print("[biz_tg] Ошибка отправки в Telegram:", e)

def _biz_post_scheduler():
    """Фоновый поток: каждые 10 минут проверяет очередь и публикует посты."""
    while True:
        try:
            if supa_on() and _biz_ig_token():
                now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                rows = _supa("GET", "bizmart_post_queue",
                             "?status=eq.queued&scheduled_at=lte.%s&order=scheduled_at.asc&limit=5" % now_iso)
                for row in (rows or []):
                    rid = row["id"]
                    try:
                        media_id = biz_ig_publish(row)
                        _supa("PATCH", "bizmart_post_queue",
                              "?id=eq.%s" % rid,
                              {"status": "published",
                               "published_at": now_iso,
                               "error": "ig_media_id:%s" % media_id})
                        _biz_tg_post(row, media_id)
                        print("[biz_post] Опубликовано:", rid, "→ IG:", media_id)
                    except Exception as e:
                        _supa("PATCH", "bizmart_post_queue",
                              "?id=eq.%s" % rid,
                              {"status": "failed", "error": str(e)[:500]})
                        print("[biz_post] Ошибка публикации %s: %s" % (rid, e))
        except Exception as e:
            print("[biz_post] Планировщик: ошибка:", e)
        time.sleep(600)   # каждые 10 минут

# ===== Сторож токенов Instagram =====
# Токены Instagram Login живут 60 дней. Продлеваем заранее и следим, не аннулировала ли
# их Meta (code 190) — так слёт виден в тот же день, а не когда упадёт публикация.
IG_TOKEN_REFRESH_DAYS = 45      # раньше 60-дневного срока
IG_TOKEN_CHECK_HOURS = 6        # как часто обходим аккаунты
_ig_dead_notified = {}          # ig_id -> когда предупреждали (чтобы не спамить в Telegram)

def _ig_now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def _ig_token_age_days(updated_at):
    """Сколько дней прошло с последнего обновления токена. Не разобрали дату — считаем, что пора."""
    if not updated_at:
        return 999
    try:
        s = str(updated_at)[:19].replace("T", " ")
        t = time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))
        return max(0, (time.time() - (t - time.timezone)) / 86400.0)
    except Exception:
        return 999

def ig_token_refresh(token):
    """Продлить долгоживущий токен Instagram Login ещё на 60 дней."""
    url = IG_GRAPH.replace("/v21.0", "") + "/refresh_access_token?grant_type=ig_refresh_token&access_token=" + _q(token)
    req = urllib.request.Request(url, headers={"User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode() or "{}")
    return d.get("access_token", "")

def ig_tokens_health(refresh=True):
    """Проверить все токены в ig_accounts. Живые и достаточно старые — продлить.
    Возвращает список: {username, ig_id, alive, refreshed, error}."""
    rows = _supa("GET", "ig_accounts", "?select=id,ig_id,username,token,updated_at") or []
    out = []
    for a in rows:
        item = {"username": a.get("username", ""), "ig_id": a.get("ig_id", ""),
                "alive": False, "refreshed": False, "error": ""}
        token = a.get("token") or ""
        try:
            url = IG_GRAPH + "/me?fields=user_id,username&access_token=" + _q(token)
            urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Shturval/1.0"}),
                                   timeout=20).read()
            item["alive"] = True
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode()[:200]
            except Exception:
                pass
            item["error"] = body or ("HTTP %s" % e.code)
        except Exception as e:
            item["error"] = str(e)[:200]
        if item["alive"] and refresh and _ig_token_age_days(a.get("updated_at")) >= IG_TOKEN_REFRESH_DAYS:
            try:
                new_tok = ig_token_refresh(token)
                if new_tok:
                    _supa("PATCH", "ig_accounts", "?id=eq.%s" % a.get("id"),
                          {"token": new_tok, "updated_at": _ig_now_iso()})
                    item["refreshed"] = True
                    print("[ig_tokens] Токен @%s продлён на 60 дней" % item["username"])
            except Exception as e:
                item["error"] = "продление: %s" % str(e)[:200]
        out.append(item)
    return out

def _ig_tokens_watchdog():
    """Фоновый поток: раз в IG_TOKEN_CHECK_HOURS проверяет токены, продлевает и
    сообщает в Telegram о слетевших (не чаще раза в сутки на аккаунт)."""
    while True:
        try:
            if supa_on():
                res = ig_tokens_health()
                dead = [r for r in res if not r["alive"]]
                chat = CFG.get("TG_REPORT_GROUP", "")
                if dead and chat and CFG.get("TG_BOT_TOKEN"):
                    now = time.time()
                    fresh = [r for r in dead if now - _ig_dead_notified.get(r["ig_id"], 0) > 86400]
                    if fresh:
                        text = ("⚠️ Instagram: слетел токен — %s\n\n"
                                "Переподключить: войти в аккаунт в браузере и открыть\n"
                                "https://shturval-backend.onrender.com/api/bizmart/ig-connect"
                                % ", ".join("@%s" % r["username"] for r in fresh))
                        try:
                            tg_send(chat, text)
                            for r in fresh:
                                _ig_dead_notified[r["ig_id"]] = now
                        except Exception as e:
                            print("[ig_tokens] Не смог предупредить в Telegram:", e)
                if dead:
                    print("[ig_tokens] Мёртвые токены:", ", ".join(r["username"] for r in dead))
        except Exception as e:
            print("[ig_tokens] Сторож: ошибка:", e)
        time.sleep(IG_TOKEN_CHECK_HOURS * 3600)

def _igbot_scheduler():
    """Фоновый поток: авто-обучение по расписанию (learn_every_days), запасной ответ
    бота в WhatsApp (через час без ответа человека) и подстраховка каталога в БД."""
    while True:
        try:
            s = _igbot_get()
            now = int(time.time())
            if s.get("learn_every_days") and s.get("learn_next") and now >= s["learn_next"]:
                igbot_learn()
        except Exception:
            pass
        try:
            _wa_fallback_sweep()      # WhatsApp: ответить клиентам, ждущим дольше wa_fallback_min
        except Exception:
            pass
        time.sleep(300)   # проверяем каждые 5 минут

def _ig_eligible_targets(account=None, max_age_hours=24):
    """Диалоги в пределах 24-часового окна Instagram (можно писать первым)."""
    now = time.time(); cutoff = now - max_age_hours * 3600
    out = []
    for c in ig_conversations():
        ts = c.get("last_ts") or 0
        ts_sec = ts / 1000.0 if ts > 1e12 else ts
        if ts_sec < cutoff:
            continue
        if account and account not in ("all", "") and c.get("account") != account:
            continue
        out.append(c)
    return out

def ig_broadcast_count(account=None):
    targets = _ig_eligible_targets(account)
    per = {}
    for c in targets:
        per[c["account"]] = per.get(c["account"], 0) + 1
    return {"eligible": len(targets), "per_account": per}

def ig_broadcast(text, account=None, max_age_hours=24, limit=500, only=None):
    targets = _ig_eligible_targets(account, max_age_hours)
    if only:
        oset = set(str(x) for x in only)
        targets = [c for c in targets if str(c.get("customer_id")) in oset]
    targets = targets[:limit]
    sent = 0; failed = 0
    for c in targets:
        try:
            ig_reply(c["account_id"], c["customer_id"], text)
            sent += 1
            time.sleep(0.5)               # бережно к лимитам Instagram
        except Exception:
            failed += 1
    return {"eligible": len(targets), "sent": sent, "failed": failed}

# ===== WhatsApp напрямую (WhatsApp Cloud API от Meta), без посредников =====
# Тот же Meta Graph API, что и реклама. Один Штурвал — несколько номеров (phone_id).
# Хранение в БД зеркалит Instagram: таблицы wa_accounts / wa_inbox / wa_names.
WA_GRAPH = "https://graph.facebook.com/v21.0"

def wa_accounts():
    """Все подключённые WhatsApp-номера компаний ЭТОГО деплоя (см. NICHE_COMPANIES):
    {phone_id, display, token, company_id}.
    Если в БД пусто, но номер задан в окружении (WA_PHONE_ID) — показываем его (одиночный режим)."""
    rows = []
    if supa_on():
        try:
            _co_list = ",".join(_q(c) for c in NICHE_COMPANIES)
            rows = _supa("GET", "wa_accounts",
                         "?company_id=in.(%s)&select=*" % _co_list) or []
        except Exception:
            rows = []
    if not rows and CFG.get("WA_PHONE_ID"):
        rows = [{"phone_id": CFG.get("WA_PHONE_ID"),
                 "display": CFG.get("WA_DISPLAY") or "WhatsApp",
                 "token": CFG.get("WA_TOKEN", ""), "company_id": COMPANY_ID}]
    return rows

def _my_wa_accounts():
    """Номера ТОЛЬКО компании текущего залогиненного — см. _my_ig_accounts()."""
    co = _req_company()
    return [a for a in wa_accounts() if a.get("company_id") == co]

def _wa_account_owned(phone_id):
    """См. _ig_account_owned() — то же самое для WhatsApp-номеров."""
    return (wa_account_map().get(str(phone_id)) or {}).get("company_id") == _req_company()

def wa_account_map():
    """phone_id -> запись номера (для маршрутизации сообщений по номерам)."""
    return {str(a.get("phone_id")): a for a in wa_accounts() if a.get("phone_id")}

def wa_token_for(phone_id):
    """Токен того номера, НА который пришло сообщение (phone_id из webhook)."""
    a = wa_account_map().get(str(phone_id))
    if a and a.get("token"):
        return a["token"]
    return CFG.get("WA_TOKEN", "")              # запасной (одиночный номер из конфига)

def wa_send(to, text, from_phone_id=None):
    """Отправить сообщение в WhatsApp. from_phone_id = НАШ номер (тот, на который писал клиент)."""
    phone_id = str(from_phone_id or CFG.get("WA_PHONE_ID", "") or "")
    token = wa_token_for(phone_id) if phone_id else CFG.get("WA_TOKEN", "")
    if not (token and phone_id):
        raise RuntimeError("WhatsApp пока не подключён (нет токена или номера). Сначала настройте приложение Meta.")
    url = WA_GRAPH + "/" + _q(phone_id) + "/messages"
    body = json.dumps({"messaging_product": "whatsapp", "to": str(to),
                       "type": "text", "text": {"body": text}}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token,
                                          "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode() or "{}")

# поддерживаемые WhatsApp типы аудио (для голосовых). webm (Chrome) Meta НЕ принимает.
WA_AUDIO_OK = ("audio/ogg", "audio/mpeg", "audio/mp4", "audio/aac", "audio/amr")

def wa_media_type(mime):
    """Свести MIME-тип файла к типу сообщения WhatsApp."""
    m = (mime or "").lower()
    if m.startswith("image/"):
        return "sticker" if "webp" in m else "image"
    if m.startswith("video/"):
        return "video"
    if m.startswith("audio/"):
        return "audio"
    return "document"

def wa_upload_media(phone_id, data, mime, filename="file"):
    """Загрузить байты в Meta (/media) и вернуть media_id для последующей отправки."""
    token = wa_token_for(phone_id) if phone_id else CFG.get("WA_TOKEN", "")
    if not (token and phone_id):
        raise RuntimeError("WhatsApp не подключён (нет токена или номера).")
    boundary = "----shturval%d" % int(time.time() * 1000)
    def field(name, val):
        return ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                % (boundary, name, val)).encode("utf-8")
    head = field("messaging_product", "whatsapp") + field("type", mime or "application/octet-stream")
    fhdr = ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: %s\r\n\r\n'
            % (boundary, filename, mime or "application/octet-stream")).encode("utf-8")
    body = head + fhdr + data + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    url = WA_GRAPH + "/" + _q(phone_id) + "/media"
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Authorization": "Bearer " + token,
                                          "Content-Type": "multipart/form-data; boundary=" + boundary,
                                          "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode() or "{}").get("id", "")

def wa_send_media(to, mtype, media_id, from_phone_id=None, caption="", filename=""):
    """Отправить медиа-сообщение по уже загруженному media_id."""
    phone_id = str(from_phone_id or CFG.get("WA_PHONE_ID", "") or "")
    token = wa_token_for(phone_id) if phone_id else CFG.get("WA_TOKEN", "")
    if not (token and phone_id):
        raise RuntimeError("WhatsApp не подключён (нет токена или номера).")
    obj = {"id": media_id}
    if caption and mtype in ("image", "video", "document"):
        obj["caption"] = caption
    if filename and mtype == "document":
        obj["filename"] = filename
    url = WA_GRAPH + "/" + _q(phone_id) + "/messages"
    body = json.dumps({"messaging_product": "whatsapp", "to": str(to),
                       "type": mtype, mtype: obj}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token,
                                          "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")

def wa_reply_media(account_id, customer_id, mtype, media_id, caption="", filename="", mime="", by="human"):
    """Оператор отправил клиенту медиа: отправить и сохранить в историю."""
    resp = wa_send_media(customer_id, mtype, media_id, account_id, caption=caption, filename=filename)
    _co = (wa_account_map().get(str(account_id)) or {}).get("company_id") or COMPANY_ID
    try:
        _supa("POST", "wa_inbox", "",
              {"company_id": _co, "sender_id": str(account_id),
               "recipient_id": str(customer_id), "text": caption or "", "mid": _wamid_of(resp),
               "ts": int(time.time() * 1000), "direction": "out", "status": "sent",
               "raw": {"by": by, "type": mtype, "media_id": media_id,
                       "mime": mime, "filename": filename, "caption": caption}})
    except Exception:
        pass

_FFMPEG_EXE = None
_FFMPEG_TRIED = False
def _ffmpeg_exe():
    """Путь к статическому ffmpeg (из pip-пакета imageio-ffmpeg). None, если недоступен."""
    global _FFMPEG_EXE, _FFMPEG_TRIED
    if _FFMPEG_TRIED:
        return _FFMPEG_EXE
    _FFMPEG_TRIED = True
    try:
        import imageio_ffmpeg
        _FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        try:
            import shutil
            _FFMPEG_EXE = shutil.which("ffmpeg")
        except Exception:
            _FFMPEG_EXE = None
    return _FFMPEG_EXE

_audio_mp3_cache = {}   # media_id -> mp3 bytes (чтобы не перекодировать при каждом проигрывании)
_AUDIO_CACHE_MAX_BYTES = 8 * 1024 * 1024    # потолок кэша перекодированных голосовых
def wa_audio_to_mp3(data, media_id=None):
    """Перекодировать аудио (ogg/opus, webm, amr…) в MP3 для Safari/всех браузеров.
    Возвращает (mp3_bytes, 'audio/mpeg') либо (data, None) если перекодировать не удалось."""
    if media_id and media_id in _audio_mp3_cache:
        return _audio_mp3_cache[media_id], "audio/mpeg"
    exe = _ffmpeg_exe()
    if not exe:
        return data, None
    try:
        import subprocess
        # 48 кбит/с моно: это голосовое сообщение, а не музыка — речь звучит так же
        # разборчиво (исходный opus и вовсе ~20 кбит/с), а файл вдвое легче и в памяти,
        # и при загрузке у клиента.
        p = subprocess.run([exe, "-hide_banner", "-loglevel", "error",
                            "-i", "pipe:0", "-vn", "-c:a", "libmp3lame", "-b:a", "48k",
                            "-ac", "1", "-ar", "24000", "-f", "mp3", "pipe:1"],
                           input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        out = p.stdout
        if p.returncode == 0 and out and len(out) > 200:
            if media_id and len(out) < 5_000_000:
                _audio_mp3_cache[media_id] = out
                # лимит по объёму, а не по числу: 200 голосовых по 5 МБ = гигабайт.
                # Вытесненное просто перекодируется заново при следующем прослушивании.
                _cap_bytes(_audio_mp3_cache, _AUDIO_CACHE_MAX_BYTES)
            return out, "audio/mpeg"
    except Exception as e:
        try: print("ffmpeg transcode failed:", e)
        except Exception: pass
    return data, None

def wa_media_download(media_id, phone_id=None):
    """Скачать медиа по media_id из Meta. Возвращает (байты, mime).
    Голосовые WhatsApp приходят в ogg/opus — Safari их не играет, поэтому перекодируем в MP3."""
    token = wa_token_for(str(phone_id or "")) if phone_id else CFG.get("WA_TOKEN", "")
    if not token:
        token = CFG.get("WA_TOKEN", "")
    if not token:
        raise RuntimeError("нет токена WhatsApp")
    req1 = urllib.request.Request(WA_GRAPH + "/" + _q(str(media_id)),
                                  headers={"Authorization": "Bearer " + token, "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req1, timeout=30) as r:
        meta = json.loads(r.read().decode() or "{}")
    murl = meta.get("url", ""); mime = meta.get("mime_type", "application/octet-stream")
    if not murl:
        raise RuntimeError("медиа недоступно")
    req2 = urllib.request.Request(murl, headers={"Authorization": "Bearer " + token, "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req2, timeout=60) as r:
        data = r.read()
    # Перекодируем «неудобные» аудиоформаты в MP3 (ogg/opus от клиентов, webm, amr, aac в ADTS).
    low = (mime or "").lower()
    if low.startswith("audio/") and not low.startswith("audio/mpeg") and "mp3" not in low:
        mp3, m2 = wa_audio_to_mp3(data, str(media_id))
        if m2:
            return mp3, m2
    return data, mime

def wa_business_profile(phone_id=None):
    """Бизнес-профиль номера (как видят клиенты) + сведения о номере."""
    phone_id = str(phone_id or CFG.get("WA_PHONE_ID", "") or "")
    token = wa_token_for(phone_id) if phone_id else CFG.get("WA_TOKEN", "")
    if not (token and phone_id):
        raise RuntimeError("WhatsApp не подключён (нет токена или номера).")
    hdr = {"Authorization": "Bearer " + token, "User-Agent": "Shturval/1.0"}
    fields = "about,address,description,email,profile_picture_url,websites,vertical"
    req = urllib.request.Request(WA_GRAPH + "/" + _q(phone_id) + "/whatsapp_business_profile?fields=" + fields, headers=hdr)
    with urllib.request.urlopen(req, timeout=20) as r:
        data = (json.loads(r.read().decode() or "{}").get("data") or [])
    prof = data[0] if data else {}
    req2 = urllib.request.Request(WA_GRAPH + "/" + _q(phone_id)
                                  + "?fields=verified_name,display_phone_number,quality_rating,code_verification_status,platform_type", headers=hdr)
    with urllib.request.urlopen(req2, timeout=20) as r:
        num = json.loads(r.read().decode() or "{}")
    return {"profile": prof, "number": num}

# имена клиентов по их WhatsApp-номеру (приходят прямо в webhook → живых запросов не нужно).
_wa_names = {}
_wa_names_ts = 0
def wa_load_names():
    global _wa_names_ts
    if time.time() - _wa_names_ts < 300 and _wa_names:
        return
    try:
        off = 0
        while True:
            rows = _supa("GET", "wa_names",
                         "?company_id=eq.%s&select=waid,name&order=waid&limit=1000&offset=%d"
                         % (_q(COMPANY_ID), off)) or []
            for row in rows:
                _wa_names[str(row.get("waid"))] = row.get("name") or ""
            if len(rows) < 1000:
                break
            off += 1000
        _wa_names_ts = time.time()
    except Exception:
        pass

def wa_customer_name(waid):
    wa_load_names()
    return _wa_names.get(str(waid), "")

def wa_save_name(waid, name):
    if not name:
        return
    _wa_names[str(waid)] = name
    try:
        _supa("POST", "wa_names", "?on_conflict=company_id,waid",
              {"company_id": COMPANY_ID, "waid": str(waid), "name": name})
    except Exception:
        pass

# защита от повторов: Meta переотправляет webhook, пока не получит 200 → не дублируем входящие
_wa_seen = set()
def _wa_seen_mid(mid):
    if not mid:
        return False
    if mid in _wa_seen:
        return True
    # ПЕРЕЖИВАЕМ РЕСТАРТ: память обнуляется на free-плане Render, а Meta переотправляет
    # webhook, пока не получит 200. Поэтому при промахе памяти проверяем БД — если это
    # сообщение уже сохранено, значит это повтор, и мы его не дублируем.
    try:
        if supa_on():
            rows = _supa("GET", "wa_inbox", "?mid=eq.%s&select=mid&limit=1" % _q(str(mid)))
            if rows:
                _wa_seen.add(mid)
                return True
    except Exception:
        pass
    _wa_seen.add(mid)
    if len(_wa_seen) > 5000:
        _wa_seen.clear()
    return False

_WA_TYPE_LABEL = {"image": "📷 фото", "video": "🎬 видео", "audio": "🎤 голосовое",
                  "voice": "🎤 голосовое", "document": "📎 документ", "sticker": "💟 стикер",
                  "location": "📍 геолокация", "contacts": "👤 контакт"}

def wa_referral_info(rows):
    """Из строк диалога достаёт рекламный referral (Click-to-WhatsApp) и определяет товар.
    referral приходит в первом сообщении клиента, пришедшего по рекламе WhatsApp/Instagram."""
    for r in rows:
        ref = (r.get("raw") or {}).get("referral")
        if ref:
            t = ((ref.get("headline") or "") + " " + (ref.get("body") or "") + " "
                 + (ref.get("source_url") or "")).lower()
            prod = "Бассейн" if ("бассей" in t or "басей" in t) else ("Чемоданы" if "чемодан" in t else "")
            return {"product": prod, "headline": ref.get("headline", "") or "",
                    "body": (ref.get("body", "") or ""), "url": ref.get("source_url", "") or "",
                    "ad_id": ref.get("source_id", "") or ""}
    return None

def wa_store_event(evt):
    """Разобрать webhook WhatsApp Cloud API и сохранить входящие сообщения в wa_inbox.
    Статусы (доставлено/прочитано) игнорируем — это не сообщения."""
    if not isinstance(evt, dict):
        return
    for entry in (evt.get("entry") or []):
        for ch in (entry.get("changes") or []):
            val = ch.get("value") or {}
            if val.get("messaging_product") != "whatsapp":
                continue
            phone_id = str((val.get("metadata") or {}).get("phone_number_id") or "")
            # имена клиентов приходят прямо в webhook (contacts) — сохраняем сразу, без доп. запросов
            for ct in (val.get("contacts") or []):
                waid = str(ct.get("wa_id") or "")
                nm = ((ct.get("profile") or {}).get("name") or "").strip()
                if waid and nm and _wa_names.get(waid) != nm:
                    wa_save_name(waid, nm)
            # Статусы НАШИХ исходящих (доставлено/прочитано) — обновляем по wamid, без понижения
            _ST_RANK = {"sent": 1, "delivered": 2, "read": 3}
            for st in (val.get("statuses") or []):
                wamid = st.get("id"); status = st.get("status")
                if not (wamid and status in _ST_RANK):
                    continue
                lower = [s for s, rk in _ST_RANK.items() if rk < _ST_RANK[status]]
                flt = "?mid=eq.%s&direction=eq.out" % _q(str(wamid))
                flt += ("&status=in.(%s)" % ",".join(lower)) if lower else "&status=is.null"
                try:
                    _supa("PATCH", "wa_inbox", flt, {"status": status})
                except Exception:
                    pass
            for msg in (val.get("messages") or []):
                sender = str(msg.get("from") or "")            # клиент
                if not sender or _wa_seen_mid(msg.get("id", "")):
                    continue
                mtype = msg.get("type") or "text"
                text = ""
                if mtype == "text":
                    text = (msg.get("text") or {}).get("body", "")
                elif mtype == "button":
                    text = (msg.get("button") or {}).get("text", "")
                elif mtype == "interactive":
                    inter = msg.get("interactive") or {}
                    text = (inter.get("button_reply") or inter.get("list_reply") or {}).get("title", "")
                # чей это номер — резолвим по phone_id, а не берём COMPANY_ID процесса вслепую:
                # в нише один процесс может обслуживать несколько компаний.
                _co = (wa_account_map().get(phone_id) or {}).get("company_id") or COMPANY_ID
                row = {"company_id": _co, "sender_id": sender, "recipient_id": phone_id,
                       "mid": msg.get("id", ""), "text": text,
                       "ts": int(str(msg.get("timestamp") or "0") or 0) * 1000,
                       "direction": "in", "raw": msg}
                _inbox_save("wa_inbox", row)
                # ИИ-бот «Акылай»: отвечает в фоне с паузой ~5 сек (вдруг клиент допишет ещё)
                if text and phone_id:
                    _wabot_schedule(sender, phone_id)

def _wa_pair(r):
    """(наш номер, клиент) из строки wa_inbox независимо от направления."""
    if r.get("direction") == "out":
        return str(r.get("sender_id")), str(r.get("recipient_id"))
    return str(r.get("recipient_id")), str(r.get("sender_id"))

def wa_rows(limit=1000):
    if not supa_on():
        return []
    try:
        return _supa("GET", "wa_inbox",
                     "?company_id=eq.%s&select=*&order=ts.desc,id.desc&limit=%d" % (_q(_req_company()), limit)) or []
    except Exception:
        return []

def _wa_disp_text(r):
    t = r.get("text") or ""
    if t:
        return t
    typ = (r.get("raw") or {}).get("type") or ""
    return _WA_TYPE_LABEL.get(typ, "📎 вложение") if typ and typ != "text" else ""

def _build_wa_conversations():
    amap = wa_account_map()
    vrows = _convos_view("wa_convos_v")
    if vrows is None:
        vrows = _legacy_convo_rows(wa_rows(), _wa_pair)
    out = []
    for r in vrows:
        acc = str(r.get("account") or ""); cust = str(r.get("customer") or "")
        out.append({"account_id": acc, "customer_id": cust,
                    "account": (amap.get(acc) or {}).get("display", acc), "channel": "wa",
                    "last_text": _wa_disp_text(r), "last_ts": int(r.get("ts") or 0),
                    "last_dir": r.get("direction", "in"), "count": 0})
    out.sort(key=lambda c: c["last_ts"], reverse=True)
    for c in out:
        c["customer"] = wa_customer_name(c["customer_id"]) or ("+" + c["customer_id"])
    return out

def wa_conversations():
    """Список диалогов WhatsApp (кэш 5с, имена — из БД, без живых запросов → быстро)."""
    return cached("wa_convos", 5, _build_wa_conversations)

def wa_clients_base():
    """База клиентов WhatsApp: номер телефона (wa_id) и имя (если известно)."""
    out = []
    for c in wa_conversations():
        nm = c.get("customer") or ""
        if nm.startswith("+"):          # это просто номер, имени нет
            nm = ""
        out.append({"phone": c.get("customer_id") or "", "name": nm,
                    "last_ts": c.get("last_ts") or 0, "count": c.get("count") or 0})
    return out

def wa_thread(account_id, customer_id):
    """Сообщения одного диалога по возрастанию времени."""
    msgs = []; pair_rows = []
    for r in _thread_rows("wa_inbox", customer_id):
        acc, cust = _wa_pair(r)
        if acc == str(account_id) and cust == str(customer_id):
            pair_rows.append(r)
            ts = int(r.get("ts") or 0)
            raw = r.get("raw") or {}
            typ = raw.get("type") or ""
            med = ""; mime = ""; fname = ""; cap = ""
            if typ in ("image", "audio", "video", "document", "sticker"):
                sub = raw.get(typ) or {}
                med = sub.get("id") or raw.get("media_id") or ""
                mime = sub.get("mime_type") or raw.get("mime") or ""
                fname = sub.get("filename") or raw.get("filename") or ""
                cap = sub.get("caption") or raw.get("caption") or ""
            if med:
                x = cap                                # реальная подпись, без авто-ярлыка
            else:
                x = r.get("text", "") or (_WA_TYPE_LABEL.get(typ, "") if typ and typ != "text" else "")
            msgs.append({"t": ("out" if r.get("direction") == "out" else "in"),
                         "x": x, "ts": ts, "mtype": typ, "med": med, "mime": mime, "fname": fname,
                         "st": (r.get("status") or ""),
                         "tm": time.strftime("%d.%m %H:%M", time.localtime(ts / 1000)) if ts > 1e12
                               else (time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts else "")})
    msgs.sort(key=lambda m: m["ts"])
    return {"msgs": msgs, "customer": wa_customer_name(customer_id) or ("+" + str(customer_id)),
            "source": wa_referral_info(pair_rows)}

def _wamid_of(resp):
    try:
        return ((resp or {}).get("messages") or [{}])[0].get("id", "") or ""
    except Exception:
        return ""

def wa_mark_read(phone_id, wamid):
    """Отметить входящее сообщение прочитанным — клиент увидит, что мы прочитали (синие галочки)."""
    phone_id = str(phone_id or CFG.get("WA_PHONE_ID", "") or "")
    token = wa_token_for(phone_id) if phone_id else CFG.get("WA_TOKEN", "")
    if not (token and phone_id and wamid):
        return
    url = WA_GRAPH + "/" + _q(phone_id) + "/messages"
    body = json.dumps({"messaging_product": "whatsapp", "status": "read",
                       "message_id": str(wamid)}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token,
                                          "User-Agent": "Shturval/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode() or "{}")
    except Exception:
        return None

def wa_reply(account_id, customer_id, text, by="human"):
    """Ответить клиенту с нужного номера и сохранить в историю.
    by='human' (ручной ответ оператора) → ИИ-бот делает паузу в этом диалоге."""
    resp = wa_send(customer_id, text, account_id)
    _co = (wa_account_map().get(str(account_id)) or {}).get("company_id") or COMPANY_ID
    try:
        _supa("POST", "wa_inbox", "",
              {"company_id": _co, "sender_id": str(account_id),
               "recipient_id": str(customer_id), "text": text, "mid": _wamid_of(resp),
               "ts": int(time.time() * 1000), "direction": "out", "status": "sent",
               "raw": {"by": by, "type": "text"}})
    except Exception:
        pass

def wa_send_template(to, template_name, from_phone_id=None, lang="ru"):
    """Отправить ШАБЛОННОЕ сообщение — можно писать клиенту ВНЕ окна 24 часов (после его
    ответа снова открывается обычное окно). Шаблон должен быть одобрен Meta."""
    phone_id = str(from_phone_id or CFG.get("WA_PHONE_ID", "") or "")
    token = wa_token_for(phone_id) if phone_id else CFG.get("WA_TOKEN", "")
    if not (token and phone_id):
        raise RuntimeError("WhatsApp не подключён (нет токена или номера).")
    url = WA_GRAPH + "/" + _q(phone_id) + "/messages"
    body = json.dumps({"messaging_product": "whatsapp", "to": str(to), "type": "template",
                       "template": {"name": template_name, "language": {"code": lang}}}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + token, "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode() or "{}")

def wa_reply_template(account_id, customer_id, template_name, lang="ru", by="human", preview=""):
    """Отправить клиенту шаблон и сохранить в историю (чтобы показать в чате)."""
    resp = wa_send_template(customer_id, template_name, account_id, lang)
    _co = (wa_account_map().get(str(account_id)) or {}).get("company_id") or COMPANY_ID
    try:
        _supa("POST", "wa_inbox", "",
              {"company_id": _co, "sender_id": str(account_id),
               "recipient_id": str(customer_id), "text": preview or ("📋 шаблон: " + template_name),
               "mid": _wamid_of(resp), "ts": int(time.time() * 1000), "direction": "out",
               "status": "sent", "raw": {"by": by, "type": "template"}})
    except Exception:
        pass
    return resp

# ===== Рассылка в WhatsApp =====
def _wa_eligible_targets(account=None, max_age_hours=24):
    """Диалоги WhatsApp в окне 24 часов — им можно писать свободным текстом."""
    now = time.time(); cutoff = now - max_age_hours * 3600
    out = []
    for c in wa_conversations():
        ts = c.get("last_ts") or 0
        ts_sec = ts / 1000.0 if ts > 1e12 else ts
        if ts_sec < cutoff:
            continue
        if account and account not in ("all", "") and c.get("account") != account:
            continue
        out.append(c)
    return out

def _wa_all_targets(account=None, min_silent_days=0):
    """Все известные WhatsApp-контакты (для рассылки по одобренному шаблону — можно вне окна).
    min_silent_days>0 → только те, кто НЕ писал дольше указанного числа дней («спящие»)."""
    thresh = (time.time() - min_silent_days * 86400) if min_silent_days else None
    out = []
    for c in wa_conversations():
        if account and account not in ("all", "") and c.get("account") != account:
            continue
        if thresh is not None:
            ts = c.get("last_ts") or 0
            ts_sec = ts / 1000.0 if ts > 1e12 else ts
            if ts_sec > thresh:          # писали свежее порога → не «спящий», пропускаем
                continue
        out.append(c)
    return out

def wa_broadcast_count(account=None, min_silent_days=0):
    win = _wa_eligible_targets(account); allc = _wa_all_targets(account)
    sleeping = _wa_all_targets(account, min_silent_days) if min_silent_days else allc
    per = {}
    for c in win:
        per[c["account"]] = per.get(c["account"], 0) + 1
    return {"eligible": len(win), "total": len(allc), "sleeping": len(sleeping),
            "per_account": per}

def wa_broadcast(text, account=None, limit=500, template="", lang="ru", min_silent_days=0, only=None):
    """template="" → свободный текст только тем, кто в окне 24ч.
    template="имя_шаблона" → одобренный Meta шаблон, уходит и «спящим» вне окна.
    min_silent_days>0 (только для шаблона) → лишь тем, кто молчит дольше N дней."""
    if template:
        targets = _wa_all_targets(account, min_silent_days)
    else:
        targets = _wa_eligible_targets(account)
    if only:
        oset = set(str(x) for x in only)
        targets = [c for c in targets if str(c.get("customer_id")) in oset]
    targets = targets[:limit]
    sent = 0; failed = 0; errs = {}
    for c in targets:
        try:
            if template:
                wa_reply_template(c["account_id"], c["customer_id"], template, lang=lang,
                                  preview=(text or ("\U0001F4CB шаблон: " + template)))
            else:
                wa_reply(c["account_id"], c["customer_id"], text)
            sent += 1
            time.sleep(0.5)
        except Exception as e:
            failed += 1
            k = str(e)[:90]; errs[k] = errs.get(k, 0) + 1
    return {"eligible": len(targets), "sent": sent, "failed": failed, "errors": errs}

def _wa_norm_num(s):
    """Привести номер к международному формату для WhatsApp (без +): 996700123456.
    Понимает местные форматы Кыргызстана: 0700123456, 700123456, +996…, 996…"""
    d = "".join(ch for ch in str(s or "") if ch.isdigit())
    if not d:
        return ""
    if d.startswith("996"):
        return d
    if d.startswith("0") and len(d) == 10:      # 0700123456 -> 996700123456
        return "996" + d[1:]
    if len(d) == 9:                              # 700123456 -> 996700123456
        return "996" + d
    if d.startswith("00"):                       # 00996… -> 996…
        return d[2:]
    return d

def wa_broadcast_numbers(numbers, template, lang="ru", account=None, limit=1000, preview=""):
    """Рассылка «холодным» номерам, с которыми переписки НЕ было.
    WhatsApp разрешает такое ТОЛЬКО одобренным шаблоном (template обязателен)."""
    if not (template or "").strip():
        return {"error": "Для номеров без переписки нужен одобренный шаблон WhatsApp."}
    phone_id = str(account or CFG.get("WA_PHONE_ID", "") or "")
    seen = set(); nums = []
    for n in (numbers or []):
        d = _wa_norm_num(n)
        if len(d) >= 8 and d not in seen:
            seen.add(d); nums.append(d)
    nums = nums[:limit]
    sent = 0; failed = 0; errs = {}
    for d in nums:
        try:
            wa_reply_template(phone_id, d, template, lang=lang,
                              preview=(preview or ("\U0001F4CB шаблон: " + template)))
            sent += 1; time.sleep(0.5)
        except Exception as e:
            failed += 1; k = str(e)[:90]; errs[k] = errs.get(k, 0) + 1
    return {"eligible": len(nums), "sent": sent, "failed": failed, "errors": errs}

# ============ TELEGRAM — приём/отправка через Bot API (проще Meta: без окна 24ч, номера и подписи) ============
TG_API = "https://api.telegram.org/bot"
def _tg_token():
    return CFG.get("TG_BOT_TOKEN", "") or ""
def tg_on():
    return bool(_tg_token())
def _tg_acct():
    """Наш «аккаунт» в Telegram — один бот (для связки/показа диалогов)."""
    return CFG.get("TG_BOT_USERNAME", "") or "telegram"
def tg_api_call(method, payload):
    tok = _tg_token()
    if not tok:
        raise RuntimeError("Telegram-бот не подключён (нет TG_BOT_TOKEN).")
    data = json.dumps(payload).encode()
    req = urllib.request.Request(TG_API + tok + "/" + method, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode() or "{}")
def tg_send(chat_id, text, biz_conn=None):
    payload = {"chat_id": str(chat_id), "text": text, "disable_web_page_preview": True}
    if biz_conn:
        payload["business_connection_id"] = biz_conn   # ответ в личку через Telegram Business
    return tg_api_call("sendMessage", payload)

_tg_names = {}
# Telegram Business: бот подключён к личному аккаунту владельца и видит его личные чаты.
_tg_biz = {"conn_id": "", "owner_id": "", "can_reply": True}   # активное бизнес-соединение
_tg_chat_conn = {}   # chat_id клиента -> business_connection_id (чтобы отвечать в личку)
def tg_customer_name(chat_id):
    return _tg_names.get(str(chat_id), "")

def tg_reply(account_id, customer_id, text, by="human"):
    """Ответ клиенту в Telegram + запись в историю. account_id — наш бот, customer_id — chat_id клиента."""
    biz = _tg_chat_conn.get(str(customer_id)) or _tg_biz.get("conn_id") or ""
    resp = tg_send(customer_id, text, biz_conn=(biz or None))
    try:
        mid = str(((resp or {}).get("result") or {}).get("message_id") or "")
    except Exception:
        mid = ""
    if mid:
        _tg_seen_mid(mid)   # чтобы «эхо» этого же сообщения из личного аккаунта не задвоилось
    try:
        _supa("POST", "tg_inbox", "",
              {"company_id": _req_company(), "sender_id": str(account_id), "recipient_id": str(customer_id),
               "text": text, "mid": mid, "ts": int(time.time() * 1000), "direction": "out",
               "status": "sent", "raw": {"by": by, "type": "text"}})
    except Exception:
        pass
    return resp

def _tg_name_from(frm):
    return (" ".join([x for x in [(frm or {}).get("first_name"), (frm or {}).get("last_name")] if x]).strip()
            or (frm or {}).get("username") or "")

def tg_store_event(evt):
    """Разобрать webhook Telegram (update) и сохранить сообщение.
    Поддержаны и обычный бот (message), и Telegram Business — личные чаты владельца
    (business_message / business_connection)."""
    if not isinstance(evt, dict):
        return
    # Соединение бота с личным аккаунтом (Telegram Business) — запоминаем, чтобы отвечать в личку.
    bc = evt.get("business_connection")
    if isinstance(bc, dict):
        _tg_biz["conn_id"] = str(bc.get("id") or "")
        _tg_biz["owner_id"] = str((bc.get("user") or {}).get("id") or "")
        _tg_biz["can_reply"] = bool(bc.get("can_reply", True)) and bool(bc.get("is_enabled", True))
        return
    biz_msg = evt.get("business_message") or evt.get("edited_business_message")
    msg = biz_msg or evt.get("message") or evt.get("edited_message")
    if not isinstance(msg, dict):
        return
    chat = msg.get("chat") or {}; frm = msg.get("from") or {}
    conn_id = str(msg.get("business_connection_id") or "")
    owner_id = _tg_biz.get("owner_id") or ""
    # В личке владелец мог написать сам со своего телефона — это исходящее «эхо».
    is_out = bool(biz_msg) and owner_id and str(frm.get("id") or "") == owner_id
    # id собеседника-клиента: для личных чатов это chat.id (не владелец).
    chat_id = str(chat.get("id") or (frm.get("id") if not is_out else "") or "")
    if not chat_id:
        return
    if _tg_seen_mid(str(msg.get("message_id") or "")):
        return
    if conn_id:
        _tg_chat_conn[chat_id] = conn_id
    if not is_out:
        nm = _tg_name_from(frm)
        if nm:
            _tg_names[chat_id] = nm
    text = msg.get("text") or msg.get("caption") or ""
    if not text:
        for k, lbl in (("photo", "\U0001F4F7 фото"), ("voice", "\U0001F3A4 голосовое"),
                       ("audio", "\U0001F3B5 аудио"), ("video", "\U0001F3AC видео"),
                       ("document", "\U0001F4CE файл"), ("sticker", "\U0001F31F стикер")):
            if msg.get(k):
                text = lbl; break
        if not text:
            text = "сообщение"
    ts = int(str(msg.get("date") or "0") or 0) * 1000
    if is_out:
        row = {"company_id": COMPANY_ID, "sender_id": _tg_acct(), "recipient_id": chat_id,
               "mid": str(msg.get("message_id") or ""), "text": text, "ts": ts,
               "direction": "out", "status": "sent", "raw": dict(msg, by="human")}
    else:
        row = {"company_id": COMPANY_ID, "sender_id": chat_id, "recipient_id": _tg_acct(),
               "mid": str(msg.get("message_id") or ""), "text": text, "ts": ts,
               "direction": "in", "raw": msg}
    _inbox_save("tg_inbox", row)
    # ИИ-бот отвечает только клиентам обычного бота, а не в личных чатах владельца.
    if not is_out and not biz_msg and msg.get("text"):
        _tgbot_schedule(chat_id)

_tg_seen = set()
def _tg_seen_mid(mid):
    if not mid:
        return False
    key = COMPANY_ID + ":" + str(mid)
    if key in _tg_seen:
        return True
    _tg_seen.add(key)
    if len(_tg_seen) > 5000:
        _tg_seen.clear()
    return False

def _tg_pair(r):
    if r.get("direction") == "out":
        return str(r.get("sender_id")), str(r.get("recipient_id"))
    return str(r.get("recipient_id")), str(r.get("sender_id"))

def tg_rows(limit=1000):
    if not supa_on():
        return []
    try:
        return _supa("GET", "tg_inbox",
                     "?company_id=eq.%s&select=*&order=ts.desc,id.desc&limit=%d" % (_q(COMPANY_ID), limit)) or []
    except Exception:
        return []

def _build_tg_conversations():
    vrows = _convos_view("tg_convos_v")
    if vrows is None:
        vrows = _legacy_convo_rows(tg_rows(), _tg_pair)
    out = []
    for r in vrows:
        acc = str(r.get("account") or ""); cust = str(r.get("customer") or "")
        nm = _tg_name_from((r.get("raw") or {}).get("from")) or _tg_names.get(cust) or ""
        out.append({"account_id": acc, "customer_id": cust, "account": _tg_acct(),
                    "channel": "tg", "last_text": r.get("text") or "",
                    "last_ts": int(r.get("ts") or 0), "last_dir": r.get("direction", "in"),
                    "count": 0, "customer": nm or ("id" + cust)})
    out.sort(key=lambda c: c["last_ts"], reverse=True)
    return out

def tg_conversations():
    return cached("tg_convos", 5, _build_tg_conversations)

def tg_thread(account_id, customer_id):
    msgs = []
    for r in _thread_rows("tg_inbox", customer_id):
        acc, cust = _tg_pair(r)
        if acc == str(account_id) and cust == str(customer_id):
            ts = int(r.get("ts") or 0)
            msgs.append({"t": ("out" if r.get("direction") == "out" else "in"),
                         "x": r.get("text", ""), "ts": ts,
                         "tm": time.strftime("%d.%m %H:%M", time.localtime(ts / 1000)) if ts > 1e12
                               else (time.strftime("%d.%m %H:%M", time.localtime(ts)) if ts else "")})
    msgs.sort(key=lambda m: m["ts"])
    return {"msgs": msgs, "customer": tg_customer_name(customer_id) or ("id" + str(customer_id))}

def tg_clients_base():
    out = []
    for c in tg_conversations():
        out.append({"chat_id": c.get("customer_id") or "", "name": c.get("customer") or "",
                    "last_ts": c.get("last_ts") or 0, "count": c.get("count") or 0})
    return out

def tg_broadcast(text, limit=500, only=None):
    """Рассылка в Telegram — без окна 24ч: можно писать всем, кто хоть раз писал боту."""
    targets = tg_conversations()
    if only:
        oset = set(str(x) for x in only)
        targets = [c for c in targets if str(c.get("customer_id")) in oset]
    targets = targets[:limit]
    sent = 0; failed = 0; errs = {}
    for c in targets:
        try:
            tg_reply(_tg_acct(), c["customer_id"], text, by="human")
            sent += 1; time.sleep(0.3)
        except Exception as e:
            failed += 1; k = str(e)[:90]; errs[k] = errs.get(k, 0) + 1
    return {"eligible": len(targets), "sent": sent, "failed": failed, "errors": errs}

# ===== ИИ-бот в Telegram (тот же «Акылай»; мгновенный режим, как в Instagram) =====
def _tgbot_history(chat_id, n=40):
    if not supa_on():
        return []
    try:
        rows = _supa("GET", "tg_inbox",
                     "?company_id=eq.%s&or=(sender_id.eq.%s,recipient_id.eq.%s)&order=ts.desc&limit=%d&select=text,direction,raw,ts"
                     % (_q(COMPANY_ID), _q(str(chat_id)), _q(str(chat_id)), int(n))) or []
        return list(reversed(rows))
    except Exception:
        return []

TGBOT_DELAY = 5.0
_tgbot_timers = {}
_tgbot_lock = threading.Lock()
def _tgbot_schedule(chat_id):
    key = str(chat_id)
    with _tgbot_lock:
        t = _tgbot_timers.get(key)
        if t:
            t.cancel()
        nt = threading.Timer(TGBOT_DELAY, _tgbot_fire, args=(chat_id, key))
        nt.daemon = True
        _tgbot_timers[key] = nt
        nt.start()
def _tgbot_fire(chat_id, key):
    with _tgbot_lock:
        _tgbot_timers.pop(key, None)
    try:
        tgbot_handle(chat_id)
    except Exception:
        pass
def tgbot_handle(chat_id):
    try:
        s = _igbot_get()
        if not s["enabled"] or not (CFG.get("ANTHROPIC_API_KEY") and supa_on()):
            return
        hist = _tgbot_history(chat_id, 40)
        hm = _hhours(s.get("handoff_min"), 5)
        cutoff = (time.time() - hm * 60) * 1000
        for r in hist:
            if (r.get("direction") == "out" and (r.get("raw") or {}).get("by") == "human"
                    and int(_num(r.get("ts")) or 0) >= cutoff):
                _igbot_bump("handoffs")
                return
        reply = _igbot_generate(hist, s)
        if not reply:
            return
        try:
            tg_reply(_tg_acct(), chat_id, reply, by="bot")
        except Exception as e:
            _igbot_log_error("Отправка в Telegram", str(e))
            return
        _igbot_bump("replies")
    except Exception:
        pass

# ====== ИИ-БОТ WhatsApp — тот же «Акылай», что и в Instagram (общие настройки и правила) ======
def _wabot_history(phone_id, customer, n=40):
    """Последние сообщения диалога с клиентом (по возрастанию времени)."""
    if not supa_on():
        return []
    try:
        rows = _supa("GET", "wa_inbox",
                     "?company_id=eq.%s&or=(sender_id.eq.%s,recipient_id.eq.%s)&order=ts.desc&limit=%d&select=text,direction,raw,ts"
                     % (_q(COMPANY_ID), _q(str(customer)), _q(str(customer)), int(n))) or []
        return list(reversed(rows))
    except Exception:
        return []

# Пауза перед ответом бота: ждём WABOT_DELAY сек — вдруг клиент допишет ещё. Каждое новое
# сообщение сбрасывает таймер; по истечении тишины бот отвечает ОДИН раз (читает всю историю).
WABOT_DELAY = 5.0
_wabot_timers = {}
_wabot_lock = threading.Lock()
def _wabot_schedule(sender, phone_id):
    key = (str(phone_id), str(sender))
    with _wabot_lock:
        t = _wabot_timers.get(key)
        if t:
            t.cancel()
        nt = threading.Timer(WABOT_DELAY, _wabot_fire, args=(sender, phone_id, key))
        nt.daemon = True
        _wabot_timers[key] = nt
        nt.start()
def _wabot_fire(sender, phone_id, key):
    with _wabot_lock:
        _wabot_timers.pop(key, None)
    try:
        wabot_handle(sender, phone_id, None)
    except Exception:
        pass

def wabot_handle(sender, phone_id, text=None, fallback=False):
    """ИИ-бот отвечает клиенту в WhatsApp. sender=клиент, phone_id=наш номер.
    Те же настройки/правила, что у Instagram-бота.
    Два режима:
    • Мгновенный (fallback=False) — бот отвечает через ~5 сек. Если оператор ответил
      в диалоге хоть раз — бот больше не вмешивается.
    • Запасной/«через час» (fallback=True, по умолчанию для WhatsApp) — мгновенно НЕ
      отвечаем; через периодический обход бот пишет сам, только если последнее сообщение
      клиента провисело без ответа дольше wa_fallback_min минут (см. _wa_fallback_sweep)."""
    try:
        s = _igbot_get()
        if not s["enabled"] or not (CFG.get("ANTHROPIC_API_KEY") and supa_on()):
            return
        # В режиме «через час» мгновенный ответ не шлём — пусть сначала ответит человек.
        if s.get("wa_fallback") and not fallback:
            return
        hist = _wabot_history(phone_id, sender, 40)
        if fallback:
            # Подстраховка от гонки: к моменту обхета человек мог уже ответить.
            if not hist or hist[-1].get("direction") == "out":
                return
        else:
            # Мгновенный режим: бот молчит, только если ЖИВОЙ менеджер отвечал НЕДАВНО
            # (в пределах handoff_hours). Если человек давно не отвечал — бот снова ведёт диалог.
            hm = _hhours(s.get("handoff_min"), 5)
            cutoff = (time.time() - hm * 60) * 1000
            for r in hist:
                if (r.get("direction") == "out" and (r.get("raw") or {}).get("by") == "human"
                        and int(_num(r.get("ts")) or 0) >= cutoff):
                    _igbot_bump("handoffs")
                    return
        reply = _igbot_generate(hist, s)
        if not reply:
            return
        try:
            resp = wa_send(sender, reply, phone_id)
        except Exception as e:
            _igbot_log_error("Отправка в WhatsApp", str(e))
            return
        _igbot_bump("replies")
        _co = (wa_account_map().get(str(phone_id)) or {}).get("company_id") or COMPANY_ID
        try:
            _supa("POST", "wa_inbox", "",
                  {"company_id": _co, "sender_id": str(phone_id), "recipient_id": str(sender),
                   "text": reply, "mid": _wamid_of(resp), "ts": int(time.time() * 1000),
                   "direction": "out", "status": "sent", "raw": {"by": "bot", "type": "text"}})
        except Exception:
            pass
    except Exception as e:
        _igbot_log_error("WhatsApp: обработка", str(e))

def _wa_fallback_sweep():
    """Запасной ответ бота в WhatsApp: если последнее сообщение в диалоге — от КЛИЕНТА
    и провисело без ответа дольше wa_fallback_min минут (по умолчанию 60), «Акылай»
    отвечает сам. Верхняя граница — 24 часа: вне 24-часового окна WhatsApp свободным
    текстом писать нельзя, да и поздно реагировать. Запускается из планировщика."""
    try:
        s = _igbot_get()
        if not s.get("enabled") or not s.get("wa_fallback"):
            return
        if not (CFG.get("ANTHROPIC_API_KEY") and supa_on()):
            return
        mins = max(5, int(s.get("wa_fallback_min") or 60))
        now = time.time()
        lo = mins * 60          # минимум висит без ответа
        hi = 24 * 3600          # окно WhatsApp — позже писать нельзя
        done = 0
        for c in wa_conversations():
            if c.get("last_dir") != "in":         # последним писал не клиент — отвечать некому
                continue
            ts = c.get("last_ts") or 0
            ts_sec = ts / 1000.0 if ts > 1e12 else ts
            age = now - ts_sec
            if age < lo or age > hi:
                continue
            try:
                wabot_handle(c.get("customer_id"), c.get("account_id"), None, fallback=True)
                done += 1
                time.sleep(1.0)                   # бережно к лимитам WhatsApp
            except Exception:
                pass
            if done >= 30:                        # за один проход — не больше 30 ответов
                break
    except Exception:
        pass


# --- 1С (Yaros DataGate): товары, остатки, цены ---
import base64, codecs

_COMPANY_CFG_CACHE = {}
def company_cfg(company=None):
    """Настройки конкретной компании (1С/реклама Meta) — сначала таблица `companies` в
    базе (компания заведена туда явно), иначе CFG/env (обратная совместимость: Бизмарт
    сегодня без строки в `companies`, значит поведение не меняется ни на бит)."""
    co = company or COMPANY_ID
    if co not in _COMPANY_CFG_CACHE:
        row = {}
        if supa_on():
            try:
                rows = _supa("GET", "companies", "?id=eq.%s&select=*" % _q(co))
                row = rows[0] if rows else {}
            except Exception:
                row = {}
        _COMPANY_CFG_CACHE[co] = {
            "yaros_url": row.get("yaros_url") or CFG.get("YAROS_URL", ""),
            "yaros_login": row.get("yaros_login") or CFG.get("YAROS_LOGIN", ""),
            "yaros_pass": row.get("yaros_pass") or CFG.get("YAROS_PASS", ""),
            "yaros_create_url": row.get("yaros_create_url") or CFG.get("YAROS_CREATE_URL", ""),
            "meta_ads_token": row.get("meta_ads_token") or CFG.get("META_ADS_TOKEN", ""),
            "meta_ad_account": row.get("meta_ad_account") or CFG.get("META_AD_ACCOUNT", ""),
            "meta_page_id": row.get("meta_page_id") or CFG.get("META_PAGE_ID", ""),
            "meta_ig_id": row.get("meta_ig_id") or CFG.get("META_IG_ID", ""),
        }
    return _COMPANY_CFG_CACHE[co]

def _yaros_request(path, company=None):
    cc = company_cfg(company)
    url = cc["yaros_url"].rstrip("/") + path
    auth = base64.b64encode(
        (cc["yaros_login"] + ":" + cc["yaros_pass"]).encode("utf-8")
    ).decode("ascii")
    return urllib.request.Request(url, headers={
        "Authorization": "Basic " + auth,
        "User-Agent": "Shturval/1.0",
    })

def yaros_get(path, company=None):
    """GET к 1С с Basic-авторизацией. Таймаут щедрый: 1С отвечает медленно."""
    with urllib.request.urlopen(_yaros_request(path, company), timeout=180) as r:
        return json.loads(r.read().decode("utf-8"))

def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0

def _price_by_type(item, type_name):
    for p in item.get("PRICES") or []:
        if p.get("TYPE") == type_name:
            return _num(p.get("PRICE"))
    return 0.0

# Каталог: 27 тысяч товаров, 30 МБ текста, ~40 сек на загрузку. Обновляем фоном и держим в памяти
# ТОЛЬКО нужные поля. Раньше разбирали целиком: 184 МБ на пике плюс 95 МБ старой копии каждые
# 30 минут, из-за этого сервер несколько раз в день падал по памяти. Теперь пик ~10-20 МБ.
_goods = {"t": 0.0, "goods": None, "cats": None, "cats_t": 0.0, "refreshing": False,
          "next_try": 0.0, "fail_n": 0}
_goods_lock = threading.Lock()
CATALOG_TTL = 1800          # каталог меняется редко — обновляем не чаще раза в 30 мин (бережём 1С)

def _good_cost(x):
    c = x.get("COST")
    return c if c is not None else _price_by_type(x, "Закупочная")

def _slim_good(g, cat_ids=None):
    """Товар для склада и поиска: только нужные поля. cat_ids — общий словарь, чтобы одинаковые
    id категорий не хранились тысячами копий."""
    cat = g.get("CATEGORY_ID")
    if cat_ids is not None:
        cat = cat_ids.setdefault(cat, cat)
    return {"TITLE": g.get("TITLE", ""), "CATEGORY_ID": cat, "PRICE": _num(g.get("PRICE")),
            "QUANTITY": _num(g.get("QUANTITY")), "COST": _good_cost(g)}

def _iter_goods(r, chunk=1 << 18):
    """Товары из ответа 1С по одному, не держа ответ в памяти целиком. Оборванный ответ или
    ответ без списка — ошибка: лучше остаться на старом каталоге, чем показать половину склада."""
    dec = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder("utf-8")()
    buf, pos = "", 0

    def more():
        nonlocal buf, pos
        b = r.read(chunk)
        if not b:
            return False
        buf = buf[pos:] + utf8.decode(b)
        pos = 0
        return True

    while True:                          # начало массива товаров
        i = buf.find('"goods"')
        j = buf.find("[", i) if i >= 0 else -1
        if j >= 0:
            pos = j + 1
            break
        if not more():
            raise ValueError("1С: в ответе нет списка товаров")
    while True:
        while pos < len(buf) and buf[pos] in " \r\n\t,":
            pos += 1
        if pos >= len(buf):
            if not more():
                raise ValueError("1С: ответ оборвался")
            continue
        if buf[pos] == "]":
            return
        try:
            obj, pos = dec.raw_decode(buf, pos)
        except ValueError:               # товар не дочитан — подгружаем следующий кусок
            if not more():
                raise ValueError("1С: ответ оборвался")
            continue
        yield obj

def _fetch_goods():
    goods, cat_ids = [], {}
    with urllib.request.urlopen(_yaros_request("/goods"), timeout=180) as r:
        for g in _iter_goods(r):
            if isinstance(g, dict):
                goods.append(_slim_good(g, cat_ids))
    return goods

def _fetch_cats():
    data = yaros_get("/categories")
    return {c.get("ID"): (c.get("TITLE") or "").strip() for c in data.get("categories", [])}

def _refresh_catalog(force=False):
    """Качает свежий каталог и АТОМАРНО заменяет кэш. НЕ держит общую блокировку —
    поэтому пользовательские запросы во время обновления отвечают мгновенно из старого кэша.
    САМ СЕБЯ ТРОТТЛИТ: успешную загрузку повторяет не чаще раза в 30 мин, а при сбоях
    1С отступает всё дольше (5→30 мин). Это резко снижает нагрузку на хрупкую 1С —
    раньше тянули 20 МБ каждые ~2 мин и сами её роняли по памяти."""
    if _goods["refreshing"]:
        return
    now = time.time()
    if not force and now < _goods.get("next_try", 0):
        return                           # ещё рано — не долбим 1С
    _goods["refreshing"] = True
    try:
        goods = _fetch_goods()           # ~40 сек, но в фоне
        if not goods:
            raise ValueError("1С вернула пустой каталог")   # склад не обнуляем, остаёмся на старом
        _goods["goods"] = goods          # подменяем разом
        _goods["t"] = now
        _goods["from_backup"] = False    # данные снова живые из 1С
        _goods["fail_n"] = 0
        _goods["next_try"] = now + CATALOG_TTL
        try:
            _goods["cats"] = _fetch_cats()
            _goods["cats_t"] = now
        except Exception:
            pass
        _save_catalog_backup(_goods["goods"], _goods["cats"])   # резервная копия в базу
    except Exception:
        # 1С не отдала каталог (обычно нехватка памяти на /goods) — отступаем всё дальше,
        # чтобы не добивать сервер: 5, 10, 20, 30 мин (максимум).
        _goods["fail_n"] = _goods.get("fail_n", 0) + 1
        _goods["next_try"] = now + min(CATALOG_TTL, 300 * (2 ** min(_goods["fail_n"] - 1, 3)))
    finally:
        _goods["refreshing"] = False
        _mem_release()

def get_goods(company=None):
    """Мгновенно отдаёт каталог из памяти. Если устарел — обновляет ФОНОМ, не задерживая ответ.
    Ждать (~50 сек) приходится только при самой первой загрузке, когда кэша ещё нет.
    У компаний, отличных от Бизмарта, своего источника товаров нет (Wildberries
    убран) — общий кэш/1С такой веткой не трогается."""
    if company and company != BIZMART_ID:
        # Источник товаров для этой компании не подключён (Wildberries убран).
        return {"goods": [], "cats": {}, "error": "Источник товаров не подключён"}
    if _goods["goods"] is not None:
        if time.time() >= _goods.get("next_try", 0) and not _goods["refreshing"]:
            threading.Thread(target=_refresh_catalog, daemon=True).start()
        return _goods["goods"]
    with _goods_lock:                    # самый первый раз — приходится дождаться
        if _goods["goods"] is not None:
            return _goods["goods"]
        try:
            _goods["goods"] = _fetch_goods()
            _goods["t"] = time.time()
        except Exception:
            b = _load_catalog_backup()   # 1С недоступна на холодном старте — отдаём копию из базы
            if b and b.get("goods"):
                _goods["goods"] = b["goods"]
                _goods["t"] = b.get("t", 0)        # старая метка → фоновый рефреш обновит, когда 1С ответит
                _goods["from_backup"] = True       # пометка «данные из резервной копии»
                if _goods["cats"] is None and b.get("cats"):
                    _goods["cats"] = b["cats"]
                threading.Thread(target=_refresh_catalog, daemon=True).start()
                return _goods["goods"]
            raise
        return _goods["goods"]

def get_categories(company=None):
    if company and company != BIZMART_ID:
        return {}
    if _goods["cats"] is None:
        try:
            _goods["cats"] = _fetch_cats()
            _goods["cats_t"] = time.time()
        except Exception:
            b = _load_catalog_backup()        # 1С молчит — берём категории из резервной копии
            _goods["cats"] = (b or {}).get("cats") or {}
    return _goods["cats"]

# ---- Резервная копия каталога в базе (переживает сон сервера и сбой 1С) ----
# Полный каталог (20 МБ) хранится только в памяти и теряется при перезапуске Render.
# Поэтому после каждой удачной загрузки сохраняем СЖАТУЮ копию нужных полей в Supabase
# (kv_cache, ключ catalog_v1). При холодном старте/сбое 1С отдаём её — без «1С недоступна».
_catalog_backup_t = {"t": 0.0}

def _save_catalog_backup(goods, cats):
    """Сжать каталог (в памяти и так только нужные поля) и положить в базу. Не чаще раза в 30 мин."""
    if not supa_on() or not goods:
        return
    if time.time() - _catalog_backup_t["t"] < 1800:
        return
    try:
        payload = json.dumps({"goods": goods, "cats": cats or {}}, ensure_ascii=False).encode("utf-8")
        packed = base64.b64encode(gzip.compress(payload, 6)).decode("ascii")
        payload = None
        kv_save("catalog_v1", {"z": packed, "n": len(goods), "t": int(time.time())})
        _catalog_backup_t["t"] = time.time()
    except Exception:
        pass

def _load_catalog_backup():
    """Достать каталог из резервной копии в базе → {'goods':[...], 'cats':{...}, 't':unix}.
    None, если копии нет."""
    try:
        v = kv_load("catalog_v1")
        if not v or not v.get("z"):
            return None
        raw = gzip.decompress(base64.b64decode(v["z"])).decode("utf-8")
        d = json.loads(raw)
        raw = None
        ids = {}                         # копии старого формата приводим к нужным полям
        d["goods"] = [_slim_good(g, ids) for g in d.get("goods") or []]
        d["t"] = v.get("t", 0)
        return d
    except Exception:
        return None

_finalize_state = {"date": ""}

def _finalize_recent_days():
    """Раз в день дотягивает прошлые дни ПОЛНОСТЬЮ из 1С (фильтр from/to) и
    перезаписывает их. Чинит занижение: дневной снимок сохранялся ВО ВРЕМЯ дня
    (частичный), а потом день «застывал» неполным. Теперь каждый завершённый день
    добирается начисто. Срабатывает один раз в сутки и только при удачной выгрузке."""
    today = _today_str()
    if _finalize_state["date"] == today:
        return
    try:
        res = backfill_sales(8, overwrite=True)   # последние 8 завершённых дней — начисто
        if not res.get("failed"):                 # дотянули без ошибок — на сегодня готово
            _finalize_state["date"] = today
    except Exception:
        pass

def _warm_sales():
    try:
        if CFG.get("YAROS_URL"):
            s = cached("sales", 30, build_sales)
            _save_sales_daily(s)
            _finalize_recent_days()               # раз в день дочинить прошлые дни начисто
    except Exception:
        pass

def _warmer():
    """Фоновый поток: держит каталог 1С, сводку amoCRM и продажи тёплыми, чтобы запросы
    отвечали мгновенно. Все три прогреваются ПАРАЛЛЕЛЬНО — на холодном старте это ~50с
    (самый долгий — каталог 20 МБ) вместо суммы ~60с при последовательной загрузке."""
    while True:
        jobs = []
        if CFG.get("YAROS_URL"):
            jobs.append(_refresh_catalog)
            jobs.append(_warm_sales)
            jobs.append(_assort_refresh)      # снимок анализа ассортимента (сам троттлит, раз в 6 ч)
        if CFG.get("AMO_TOKEN"):
            jobs.append(_refresh_overview)
        ths = [threading.Thread(target=j, daemon=True) for j in jobs]
        for t in ths: t.start()
        for t in ths: t.join()
        _mem_release()                    # всё, что освободили прогревы, отдаём системе
        time.sleep(110)

# ====== Крупные категории товаров (по запросу владельца) ======
# 1С-категории «грязные» (бренды/этажи/группы), поэтому раскладываем товары
# по 14 понятным категориям эвристикой: по словам в названии группы + товара.
SUPER_CATS = ["Одежда", "Обувь", "Детские товары", "Аксессуары", "Бытовая техника",
              "Книги", "Личная гигиена и бытхимия", "Электроника", "Дом и сад",
              "Религиозные товары", "Канцтовары", "Автотовары", "Красота и уход",
              "Спорт и отдых"]

# порядок = приоритет (специфичные раньше общих)
_SCAT_RULES = [
    ("Религиозные товары", ["мусулман", "тасбих", "миск", "намаз", "коран", "четк", "чётк",
                            "жайнамаз", "хиджаб", "ислам", "религ", "сажда", "сурма"]),
    ("Автотовары", ["автотовар", "автомобиль", "для авто", "для машины", "моторное масло",
                    "омыватель", "авто ", "автомоб"]),
    ("Детские товары", ["игрушк", "кукла", "коляск", "памперс", "подгузник", "соск",
                        "пустышк", "погремушк", "детское питание", "манеж", "ходунк", "конструктор"]),
    ("Электроника", ["телефон", "смартфон", "наушник", "зарядк", "кабель", "повербанк",
                     "power bank", "флешк", "колонка", "ноутбук", "планшет", "мышк",
                     "клавиатур", "смарт-час", "смарт час", "адаптер", "роутер"]),
    ("Бытовая техника", ["бытовая техник", "утюг", "пылесос", "фен ", "чайник", "блендер",
                         "миксер", "мясорубк", "микроволнов", "плита", "холодильник",
                         "стиральн", "обогреват", "вентилятор", "тостер", "кофеварк",
                         "мультиварк", "электрочайник", "соковыжимал", "электробритв"]),
    ("Канцтовары", ["ручка", "тетрад", "карандаш", "канцтовар", "блокнот", "маркер", "клей",
                    "ножниц", "степлер", "папка", "дневник", "точилк", "ластик", "фломастер",
                    "альбом для рис"]),
    ("Книги", ["книга", "книги", "журнал", "учебник"]),
    ("Красота и уход", ["косметик", "помада", "тушь", "крем для лица", "маска для лица",
                        "лак для ногт", "духи", "парфюм", "макияж", "тени для век", "пудра",
                        "румяна", "для бровей", "ресниц", "маникюр", "сыворотк", "тональн",
                        "бальзам для губ"]),
    ("Личная гигиена и бытхимия", ["мыло", "гель для душа", "шампунь", "зубн", "паста",
                                   "прокладк", "влажные салф", "туалетная бумага", "порошок",
                                   "моющ", "чистящ", "отбеливат", "освежитель", "бытхими",
                                   "хоз товар", "хозтовар", "дезодорант", "кондиционер для бель",
                                   "средство для", "салфетк", "солфетк"]),
    ("Спорт и отдых", ["спорт", "мяч", "гантел", "скакалк", "велосипед", "палатк", "термос",
                       "бутылка для воды", "фитнес", "йога", "самокат", "ракетк", "эспандер"]),
    ("Обувь", ["обувь", "туфли", "кроссовк", "кеды", "ботин", "сапог", "тапочк", "сандал",
               "сланц", "балетк", "угги", "бут кийим", "босонож"]),
    ("Дом и сад", ["полотенц", "палотенц", "одеяло", "плед", "подушк", "простын", "постельн",
                   "скатерт", "фартук", "штор", "ковер", "ковёр", "посуд", "тарелк", "кастрюл",
                   "сковород", "кружк", "стакан", "горшок", "лейк", "банный набор", "комплект бель",
                   "покрывал", "наматрасник", "зеркал", "веник", "швабр", "корзин"]),
    ("Аксессуары", ["сумк", "кошелек", "кошелёк", "ремень", "очки", "зонт", "бижутер", "браслет",
                    "серьг", "серёж", "цепочк", "заколк", "резинк для волос", "часы", "перчатк",
                    "шарф", "ремешок", "бейсболк", "кепк", "рюкзак"]),
    ("Одежда", ["одежда", "футболк", "толстовк", "кофта", "трус", "бюстгалтер", "джинс", "штаны",
                "трико", "колготк", "лосин", "шапк", "носк", "пальто", "плащ", "безрукавк",
                "куртк", "топик", "пижам", "кольсон", "двойка", "костюм", "плать", "юбка",
                "рубашк", "свитер", "водолазк", "шорт", "нижнего бель", "нижнее бель", "брюки",
                "халат", "термобель", "белье", "бельё", "комбинезон", "сарафан", "блузк",
                "жилет", "манто", "комплект"]),
]

def super_category(text):
    t = (text or "").lower()
    for name, kws in _SCAT_RULES:
        for kw in kws:
            if kw in t:
                return name
    return "Прочее"

def _good_scat(x, cats):
    return super_category((cats.get(x.get("CATEGORY_ID"), "") or "") + " " + (x.get("TITLE", "") or ""))

def build_inventory(company=None):
    """Лёгкая сводка по складу для дашборда «Товары»."""
    goods = get_goods(company)
    cats = get_categories(company)
    total_units = 0.0
    retail_value = 0.0
    cost_value = 0.0
    in_stock = 0
    by_cat = {}
    by_scat = {}        # по 14 крупным категориям
    low = []
    no_cost_units = 0  # штук без закупочной цены (себестоимость по ним неизвестна)
    for x in goods:
        qty = _num(x.get("QUANTITY"))
        price = _num(x.get("PRICE"))
        cost = _good_cost(x)
        # Стоимость склада считаем С УЧЁТОМ отрицательных остатков (пересорт): по факту в 1С
        # минусы уменьшают оценку, иначе склад завышается (плюсы где-то тоже завышены).
        # Наличие, категории и «на исходе» — только по плюсовым остаткам.
        retail_value += qty * price
        cost_value += qty * cost
        if qty <= 0:
            continue
        total_units += qty
        if cost == 0:
            no_cost_units += qty
        in_stock += 1
        cat = cats.get(x.get("CATEGORY_ID"), "Без категории") or "Без категории"
        agg = by_cat.setdefault(cat, {"value": 0.0, "units": 0.0, "count": 0})
        agg["value"] += qty * price
        agg["units"] += qty
        agg["count"] += 1
        sc = _good_scat(x, cats)
        sa = by_scat.setdefault(sc, {"value": 0.0, "units": 0.0, "count": 0})
        sa["value"] += qty * price
        sa["units"] += qty
        sa["count"] += 1
        if qty <= 3:
            low.append({"title": x.get("TITLE", ""), "qty": int(qty),
                        "category": cat})
    categories = [{"title": k, "value": round(v["value"]),
                   "units": int(v["units"]), "count": v["count"]}
                  for k, v in sorted(by_cat.items(), key=lambda i: -i[1]["value"])][:8]
    # топ категорий по КОЛИЧЕСТВУ штук (для круговой диаграммы «чего больше всего»)
    cats_units = [{"title": k, "units": int(v["units"]), "count": v["count"]}
                  for k, v in sorted(by_cat.items(), key=lambda i: -i[1]["units"])][:8]
    # топ категорий по СТОИМОСТИ (для диаграммы «где больше всего денег»)
    cats_value = [{"title": k, "value": round(v["value"]), "units": int(v["units"]),
                   "count": v["count"]}
                  for k, v in sorted(by_cat.items(), key=lambda i: -i[1]["value"])][:8]
    # ВСЕ категории (для браузера категорий и фильтров)
    all_cats = [{"title": k, "value": round(v["value"]), "units": int(v["units"]),
                 "count": v["count"]}
                for k, v in sorted(by_cat.items(), key=lambda i: -i[1]["count"])]
    # 14 крупных категорий — в фиксированном порядке владельца, плюс «Прочее» в конце
    super_cats = []
    for name in SUPER_CATS + ["Прочее"]:
        v = by_scat.get(name)
        if v and v["count"] > 0:
            super_cats.append({"title": name, "value": round(v["value"]),
                               "units": int(v["units"]), "count": v["count"]})
    # «на исходе»: отдаём весь список (qty 1–3) с категорией — фильтрацию делает фронт
    low_out = sorted(low, key=lambda x: x["qty"])[:800]
    _inv_res = {
        "cats_units": cats_units,
        "cats_value": cats_value,
        "all_cats": all_cats,
        "super_cats": super_cats,
        "total_sku": len(goods),
        "in_stock": in_stock,
        "total_units": int(total_units),
        "retail_value": round(retail_value),
        "cost_value": round(cost_value),
        "margin_value": round(retail_value - cost_value),
        "no_cost_units": int(no_cost_units),
        "categories": categories,
        "low": low_out,
        "updated": time.strftime("%H:%M:%S"),
    }
    if company and company != BIZMART_ID:
        # WB не отдаёт закупочную цену — cost_value/margin_value были бы враньём
        # (0 закупки → «наценка» = вся розница). Честно помечаем как неизвестные.
        _inv_res["cost_value"] = None
        _inv_res["margin_value"] = None
        _inv_res["no_cost_data"] = True
        _inv_res["error"] = "Источник данных не подключён"
        return _inv_res
    if _goods.get("from_backup"):      # каталог взят из резервной копии (1С недоступна)
        _inv_res["stale"] = True
        if _goods.get("t"):
            _inv_res["updated"] = time.strftime("%d.%m %H:%M", time.localtime(_goods["t"]))
    else:
        kv_save("inventory", _inv_res)     # запоминаем последний удачный снимок склада
    return _inv_res

def get_inventory(company=None):
    """Сводка склада, устойчивая к сбоям 1С: при ошибке отдаёт последний снимок из базы.
    Для НЕ-Бизмарт компаний (WB) — свой кэш-ключ, без общего файлового снимка 1С."""
    if company and company != BIZMART_ID:
        return cached("inventory_%s" % company, 120, lambda: build_inventory(company))
    try:
        return cached("inventory", 120, build_inventory)
    except Exception:
        d = kv_load("inventory")
        if d:
            d = dict(d); d["stale"] = True
            return d
        raise

def build_categories(company=None):
    cats = get_categories(company)
    items = [{"id": k, "title": v} for k, v in cats.items() if v]
    items.sort(key=lambda i: i["title"])
    return {"categories": items}

def yaros_create_good(payload, company=None):
    """Создать товар в 1С. Работает, когда задан YAROS_CREATE_URL (метод от 1С-программиста)."""
    cc = company_cfg(company)
    url = cc["yaros_create_url"].strip()
    if not url:
        return {"ok": False, "pending": True,
                "error": "Добавление в 1С ещё не подключено — ждём метод записи от 1С-программиста."}
    auth = base64.b64encode((cc["yaros_login"] + ":" + cc["yaros_pass"]).encode()).decode()
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Authorization": "Basic " + auth,
                                          "Content-Type": "application/json",
                                          "User-Agent": "Shturval/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read().decode("utf-8"))
        _goods["t"] = 0.0  # сбросить кэш, чтобы новый товар появился в списке
        return {"ok": True, "result": res}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": "1С ответила ошибкой HTTP {}".format(e.code)}
    except Exception as e:
        return {"ok": False, "error": str(e)}

def search_products(q, page, per=50, cat=None, in_stock=False, scat=None, company=None):
    goods = get_goods(company)
    cats = get_categories(company)
    q = (q or "").strip().lower()
    cat = (cat or "").strip().lower()
    scat = (scat or "").strip()
    items = goods
    if q:
        items = [x for x in items if q in (x.get("TITLE", "") or "").lower()]
    if cat:
        items = [x for x in items
                 if cat in (cats.get(x.get("CATEGORY_ID"), "") or "").lower()]
    if scat:                          # фильтр по крупной категории (одна из 14 + Прочее)
        items = [x for x in items if _good_scat(x, cats) == scat]
    if in_stock:
        items = [x for x in items if _num(x.get("QUANTITY")) > 0]
    total = len(items)
    start = max(0, (page - 1) * per)
    out = []
    for x in items[start:start + per]:
        out.append({
            "title": x.get("TITLE", ""),
            "category": cats.get(x.get("CATEGORY_ID"), "—") or "—",
            "price": _num(x.get("PRICE")),
            "cost": _good_cost(x),
            "qty": int(_num(x.get("QUANTITY"))),
        })
    res = {"total": total, "page": page, "per": per, "items": out}
    if not (company and company != BIZMART_ID) and _goods.get("from_backup"):
        res["stale"] = True
        if _goods.get("t"):
            res["updated"] = time.strftime("%d.%m %H:%M", time.localtime(_goods["t"]))
    return res


# ====== ПРОДАЖИ (чеки из 1С, /receipts/v2) ======
# Эндпоинт отдаёт чеки ТОЛЬКО за сегодня (параметры дат игнорирует). Историю по дням
# копим сами: периодически сохраняем дневной итог в Supabase (таблица sales_daily).
def _recv_ts(v):
    """Время чека → Unix-секунды. Сейчас 1С отдаёт число (сек), но в доках указан ISO 8601 —
    поддержим оба формата, чтобы не сломаться при возможной смене."""
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str) and v:
        s = v.strip().replace("Z", "+00:00")
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                return int(time.mktime(time.strptime(s[:19], fmt[:19].replace("%z", ""))))
            except Exception:
                pass
    return 0

def build_sales(from_ts=None, to_ts=None, date_label=None):
    """Сводка продаж из чеков 1С. По умолчанию — за сегодня. Если переданы from_ts/to_ts
    (Unix-секунды) — за период: 1С поддерживает фильтр дат с 24.06.2026 (ТОЛЬКО unix-секунды,
    параметры from/to). date_label — какой датой пометить результат (для докачки истории).
    Возвраты идут с минусом (qty/сумма/прибыль), поэтому чистая выручка = простая сумма receiptTotal."""
    path = "/receipts/v2"
    if from_ts:
        path += "?from=%d" % int(from_ts) + (("&to=%d" % int(to_ts)) if to_ts else "")
    data = yaros_get(path)
    receipts = data.get("receipts", []) if isinstance(data, dict) else []
    sales_count = 0; gross = 0.0; net = 0.0; profit = 0.0
    returns_count = 0; returns_sum = 0.0
    by_pay = {}; by_seller = {}; by_product = {}; by_seller_pay = {}
    rows = []; loss_items = []
    for x in receipts:
        total = _num(x.get("receiptTotal"))
        is_return = x.get("operationType") == "Возврат" or total < 0
        net += total
        # Как в build_assortment: у ~2% продаж скидка на весь чек (1С не пишет её в строки) —
        # строку приводим к фактической сумме чека, прибыль = она − себестоимость.
        # Тогда прибыль дня сходится с выручкой дня и с «Отчётом по продажам».
        _its = x.get("items", [])
        _isum = sum(_num(it.get("saleAmount")) for it in _its)
        _f = (total / _isum) if abs(_isum) > 0.005 else 1.0
        for it in _its:
            _rev = _num(it.get("saleAmount")) * _f
            _pr = _rev - _num(it.get("costPrice"))
            profit += _pr
            nm = (it.get("name") or "").strip() or "—"
            p = by_product.setdefault(nm, {"qty": 0.0, "sum": 0.0, "profit": 0.0})
            p["qty"] += _num(it.get("qty"))
            p["sum"] += _rev
            p["profit"] += _pr
            # контроль потерь — только продажи (возвраты не считаем): 0/1 сом за штуку
            # или отдано за ≤20% прайсовой суммы строки (= скидка ≥80%).
            if not is_return:
                q = _num(it.get("qty")) or 1
                sa = _rev                         # фактически оплачено (со скидкой на чек)
                pline = _num(it.get("price")) * q
                unit = (sa / q) if q else sa
                kind = None
                if unit < 0.5:
                    kind = "zero"
                elif unit < 1.5:
                    kind = "one"
                elif pline > 0 and sa / pline <= 0.2:
                    kind = "big"
                if kind:
                    loss_items.append({
                        "name": nm, "qty": int(round(q)), "price": round(pline),
                        "sale": round(sa), "cost": round(_num(it.get("costPrice"))),
                        "profit": round(_pr),
                        "disc": (round((1 - sa / pline) * 100) if pline > 0 else 0),
                        "kassa": (x.get("seller") or "—").strip() or "—", "kind": kind,
                    })
        if is_return:
            returns_count += 1; returns_sum += -total
        else:
            sales_count += 1; gross += total
        pays = x.get("AllPaymentMethods") or [{"name": x.get("paymentMethod"), "summ": total}]
        # Сдача: 1С пишет внесённые наличные (например 2000 на чек 1660), а не оставшиеся в
        # кассе. Если оплат больше суммы чека — излишек выдан сдачей из наличных, вычитаем.
        _over = sum(_num(pm.get("summ")) for pm in pays) - total
        if total > 0 and _over > 0.5:
            pays = [dict(pm) for pm in pays]
            for pm in pays:
                if (pm.get("name") or "").strip().lower().startswith("налич") and _num(pm.get("summ")) > 0:
                    _cut = min(_over, _num(pm.get("summ")))
                    pm["summ"] = _num(pm.get("summ")) - _cut; _over -= _cut
                    if _over <= 0.5:
                        break
        for pm in pays:
            nm = (pm.get("name") or "—").strip() or "—"
            by_pay[nm] = by_pay.get(nm, 0.0) + _num(pm.get("summ"))
        s = (x.get("seller") or "—").strip() or "—"
        agg = by_seller.setdefault(s, {"count": 0, "sum": 0.0})
        agg["count"] += 1; agg["sum"] += total
        sp = by_seller_pay.setdefault(s, {})
        for pm in pays:
            nm = (pm.get("name") or "—").strip() or "—"
            sp[nm] = sp.get(nm, 0.0) + _num(pm.get("summ"))
        ts = _recv_ts(x.get("dateTime"))
        items_text = "; ".join("{} ×{}".format((it.get("name") or "").strip(),
                               int(_num(it.get("qty")))) for it in x.get("items", [])[:6])
        rows.append({"num": x.get("receiptNumber"),
                     "time": time.strftime("%H:%M", time.localtime(ts)) if ts else "",
                     "ts": ts, "total": round(total, 2), "pay": x.get("paymentMethod") or "—",
                     "seller": s, "type": "Возврат" if is_return else "Продажа",
                     "items": items_text})
    rows.sort(key=lambda r: r.get("ts") or 0, reverse=True)
    pay_list = [{"name": k, "sum": round(v)} for k, v in sorted(by_pay.items(), key=lambda i: -i[1])]
    seller_list = [{"name": k, "count": v["count"], "sum": round(v["sum"])}
                   for k, v in sorted(by_seller.items(), key=lambda i: -i[1]["sum"])]
    top = [{"name": k, "qty": int(v["qty"]), "sum": round(v["sum"]), "profit": round(v["profit"])}
           for k, v in sorted(by_product.items(), key=lambda i: -i[1]["sum"])][:20]
    return {
        "date": date_label or _today_str(),
        "sales_count": sales_count, "net_sales": round(net), "gross_sales": round(gross),
        "profit": round(profit), "avg_check": round(gross / sales_count) if sales_count else 0,
        "returns_count": returns_count, "returns_sum": round(returns_sum),
        "by_pay": pay_list, "by_seller": seller_list, "top_products": top,
        "by_seller_pay": {k: {n: round(v) for n, v in v2.items()} for k, v2 in by_seller_pay.items()},
        "loss_items": sorted(loss_items, key=lambda r: -r["cost"])[:200],
        "receipts": rows[:80], "total_receipts": len(receipts),
        "updated": time.strftime("%H:%M:%S"),
    }

def _save_sales_daily(s):
    """Сохранить день в Supabase: итог (для графика) + полную детализацию `detail`
    (кассы, оплаты, топ товаров, чеки) — чтобы можно было открыть любой прошлый день целиком."""
    if not supa_on() or not s:
        return
    try:
        rec = {"company_id": COMPANY_ID, "date": s.get("date"),
               "receipts": s.get("sales_count", 0), "sales": s.get("net_sales", 0),
               "profit": s.get("profit", 0), "returns_count": s.get("returns_count", 0),
               "returns_sum": s.get("returns_sum", 0), "detail": s}
        _supa("POST", "sales_daily", "?on_conflict=company_id,date", rec)
    except Exception:
        try:   # вдруг колонка detail ещё не добавлена — сохраним хотя бы итог
            rec.pop("detail", None)
            _supa("POST", "sales_daily", "?on_conflict=company_id,date", rec)
        except Exception:
            pass
    _sales_hist_bust()     # история и прогноз читают эту таблицу — пусть увидят свежий день

_sales_last = {"data": None}   # последний удачный снимок продаж за сегодня (на случай сбоя 1С)

def sales_day(date):
    """Сводка продаж за конкретный день. Сегодня — живьём из 1С; прошлые дни — из нашей
    базы (Supabase), куда мы сохраняем полную детализацию каждый день.
    Если 1С временно недоступна (бывает «Истекло время ожидания сеанса», HTTP 406) —
    отдаём последний сохранённый снимок за сегодня, помечая stale=True, а не ошибку."""
    if not date or date == _today_str():
        try:
            s = cached("sales", 30, build_sales)
            _sales_last["data"] = s
            return s
        except Exception:
            if _sales_last.get("data"):
                d = dict(_sales_last["data"]); d["stale"] = True; return d
            if supa_on():
                try:
                    # самый свежий сохранённый день (сегодняшний, если есть; иначе последний доступный)
                    rows = _supa("GET", "sales_daily",
                                 "?company_id=eq.%s&order=date.desc&limit=1&select=date,detail"
                                 % _q(COMPANY_ID))
                    if rows and rows[0].get("detail"):
                        d = dict(rows[0]["detail"]); d["stale"] = True
                        d["stale_date"] = rows[0].get("date")
                        return d
                except Exception:
                    pass
            raise
    if not supa_on():
        return {"error": "База данных не настроена", "receipts": [], "date": date}
    try:
        rows = _supa("GET", "sales_daily",
                     "?company_id=eq.%s&date=eq.%s&select=detail" % (_q(COMPANY_ID), _q(date)))
        if rows and rows[0].get("detail"):
            d = dict(rows[0]["detail"]); d["from_db"] = True; d["date"] = date
            return d
        return {"empty": True, "date": date, "receipts": [],
                "error": "За этот день у нас ещё нет сохранённых данных."}
    except Exception as e:
        return {"error": str(e), "receipts": [], "date": date}

# ===== Ежедневный отчёт (кассы): автосбор способов оплаты из чеков 1С =====
def _rpt_pay_key(name):
    """Название способа оплаты из чека 1С (AllPaymentMethods[].name) → ключ поля кассы
    в дневном отчёте (см. RPT_FIELDS во фронтенде). Реальные значения сверены вживую
    2026-07-27 через /receipts/v2: 'Наличный', 'Мбанк', 'Оптима 1', 'Оптима 2 ',
    'Payda Оптима ', 'М+', 'Онлайн  перевод', 'Онлайн  наличка' (пробелы у 1С
    нестабильны — нормализуем). Способ без соответствия ниже (например
    "Безналичный"/карта — такого поля больше нет) попадает в "_unmatched"."""
    n = re.sub(r"\s+", " ", (name or "").strip().lower())
    if "payda" in n or "пайда" in n:
        return "payda"
    if "онлайн" in n and "перевод" in n:
        return "onl_per"
    if "онлайн" in n and "нал" in n:
        return "onl_nal"
    if "налич" in n:
        return "obshiy"
    if "мбанк" in n:
        return "mbank"
    if "оптима" in n:
        if "1" in n:
            return "optima1"
        if "2" in n:
            return "optima2"
    if "зеро" in n or n == "zero":
        return "zero"
    if "cash2u" in n:
        return "cash2u"
    if n.replace(" ", "") in ("м+", "m+"):
        return "m_plus"
    return None

def _rpt_kassa_num(name):
    """Номер кассы из названия ('Касса №1', '1-Касса', 'Касса 2', ...) → int или None."""
    m = re.search(r"\d+", name or "")
    return int(m.group()) if m else None

def _rpt_auto_pay(by_seller_pay):
    """{продавец: {способ_оплаты: сумма}} из build_sales → {номер_кассы: {ключ_поля: сумма}}.
    Способ оплаты без известного соответствия (новый в 1С, ещё не описан в _rpt_pay_key)
    не пропадает молча — попадает в "_unmatched", чтобы касса не потеряла деньги незаметно."""
    out = {}
    for seller, pays in (by_seller_pay or {}).items():
        num = _rpt_kassa_num(seller)
        if num is None:
            continue
        row = out.setdefault(num, {})
        for name, val in (pays or {}).items():
            key = _rpt_pay_key(name)
            if key:
                row[key] = row.get(key, 0) + round(val)
            else:
                row["_unmatched"] = row.get("_unmatched", 0) + round(val)
    return out

def _rpt_iso_from_ru(date_ru):
    parts = (date_ru or "").split(".")
    if len(parts) != 3:
        return None
    d, m, y = parts
    return "%s-%s-%s" % (y, m, d)

def rpt_auto_data_for_date(date_ru):
    """Автосчёт для дневного отчёта за конкретный день (ДД.ММ.ГГГГ): способы оплаты по кассам
    + подозрительные позиции (контроль потерь — 0/1 сом, скидка ≥80%). Сегодня — живьём из 1С
    (кэш 30с внутри sales_day/build_sales); прошлые дни — из сохранённого в Supabase детального
    снимка (sales_daily.detail), если он там есть."""
    iso = _rpt_iso_from_ru(date_ru)
    if not iso:
        return {"pay": {}, "loss_items": []}
    try:
        s = sales_day(iso)
    except Exception:
        return {"pay": {}, "loss_items": []}
    if not isinstance(s, dict):
        return {"pay": {}, "loss_items": []}
    return {"pay": _rpt_auto_pay(s.get("by_seller_pay", {})),
            "loss_items": s.get("loss_items", [])}

# Короткий кэш истории продаж и прогноза: дашборд и «Главная» спрашивают их при каждом
# открытии, а таблица sales_daily меняется раз в ~2 минуты (прогрев продаж) — сбрасываем
# кэш при каждой записи дня (_save_sales_daily), так что свежесть та же.
_SALES_HIST_CACHE = {}     # days -> (ts, ответ); до 400 строк по 5 чисел — килобайты
_SALES_HIST_TTL = 60
_FORECAST_CACHE = {"t": 0.0, "data": None}
_FORECAST_TTL = 60

# Поколение данных sales_daily: растёт при каждой записи дня. Расчёт, начатый до записи,
# не кладёт свой (уже устаревший) результат в кэш — иначе он прожил бы ещё 60 с.
_SALES_GEN = [0]

def _sales_hist_bust():
    _SALES_GEN[0] += 1
    _SALES_HIST_CACHE.clear()
    _FORECAST_CACHE["data"] = None

def sales_history(days=14):
    """История продаж по дням из Supabase (последние N дней, по возрастанию даты)."""
    if not supa_on():
        return {"days": []}
    days = int(days)
    ent = _SALES_HIST_CACHE.get(days)
    if ent and (time.time() - ent[0]) < _SALES_HIST_TTL:
        return ent[1]
    gen = _SALES_GEN[0]
    try:
        # только нужные колонки: в строке дня ещё лежит `detail` (все чеки дня, ~20 КБ) —
        # с select=* 400 дней весили 8,4 МБ и разворачивались в памяти сервера на каждом
        # открытии дашборда; так — ~33 КБ
        rows = _supa("GET", "sales_daily",
                     "?company_id=eq.%s&select=date,sales,profit,receipts,returns_sum"
                     "&order=date.desc&limit=%d" % (_q(COMPANY_ID), days))
        rows = sorted(rows or [], key=lambda r: r.get("date") or "")
        out = [{"date": r.get("date"), "sales": round(_num(r.get("sales"))),
                "profit": round(_num(r.get("profit"))), "receipts": int(_num(r.get("receipts"))),
                "returns_sum": round(_num(r.get("returns_sum")))} for r in rows]
    except Exception as e:
        return {"days": [], "error": str(e)}
    res = {"days": out}
    if gen != _SALES_GEN[0]:
        return res              # пока читали, записали новый день — в кэш не кладём
    _SALES_HIST_CACHE[days] = (time.time(), res)
    try:
        if len(_SALES_HIST_CACHE) > 6:          # разные «days» — не копим
            _SALES_HIST_CACHE.pop(min(_SALES_HIST_CACHE.items(), key=lambda kv: kv[1][0])[0], None)
    except Exception:
        pass
    return res


# ==================== ПРОГНОЗ ВЫРУЧКИ ====================
# Модель выбрана бэктестом на реальных данных (август 2026): линейный тренд по
# 14 дням × коэффициент дня недели даёт среднюю ошибку ~11% и НЕ занижает
# систематически. Медиана за 28 дней ошибалась на 28% и промахивалась вниз
# каждый день подряд — длинная медиана не успевает за растущим сезоном.
_FC_CURVE_TTL = 7 * 86400          # форма дня меняется медленно — кэш на неделю
_FC_DOW_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def _fc_dow(ds):
    """День недели даты 'ГГГГ-ММ-ДД': 0=Пн … 6=Вс."""
    import datetime
    return datetime.date.fromisoformat(ds[:10]).weekday()


def _fc_med(vals):
    v = sorted(float(x) for x in vals)
    if not v:
        return 0.0
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def _fc_hour_curve(wd, today_str):
    """Доля дневной выручки, накопленная к каждому часу, для дня недели wd.
    Считаем по трём последним таким же дням недели и кэшируем: обход чеков
    тяжёлый, а форма дня стабильна."""
    key = "fc_curve_%d" % int(wd)
    c = kv_load(key)
    if isinstance(c, dict) and c.get("shares") and (time.time() - _num(c.get("ts"))) < _FC_CURVE_TTL:
        try:
            return {int(k): float(v) for k, v in c["shares"].items()}
        except Exception:
            pass
    import datetime
    d0 = datetime.date.fromisoformat(today_str[:10])
    acc = {}
    got = 0
    for i in range(1, 6):
        if got >= 3:
            break
        d = (d0 - datetime.timedelta(days=7 * i)).isoformat()
        try:
            f, t = _day_bounds(d)
            recs = (yaros_get("/receipts/v2?from=%d&to=%d" % (f, t)) or {}).get("receipts", []) or []
        except Exception:
            continue
        by_h = [0.0] * 24
        tot = 0.0
        for x in recs:
            v = _num(x.get("receiptTotal"))
            if v <= 0:                     # возвраты форму дня не описывают
                continue
            h = time.localtime(int(_num(x.get("dateTime")))).tm_hour
            by_h[h] += v
            tot += v
        if tot <= 0:
            continue
        got += 1
        s = 0.0
        for h in range(24):
            s += by_h[h]
            acc.setdefault(h, []).append(s / tot)
    if not got:
        return None
    shares = {h: _fc_med(v) for h, v in acc.items()}
    try:
        kv_save(key, {"ts": int(time.time()), "shares": {str(k): v for k, v in shares.items()}})
    except Exception:
        pass
    return shares


def _fc_level(vals):
    """Уровень на следующий день по линейному тренду последних 14 значений."""
    n = len(vals)
    if n < 2:
        return vals[-1] if vals else 0.0
    xs = list(range(n))
    mx = sum(xs) / n
    my = sum(vals) / n
    den = sum((x - mx) ** 2 for x in xs) or 1.0
    b = sum((xs[i] - mx) * (vals[i] - my) for i in range(n)) / den
    return max(0.0, my + b * (n - mx))


def _fc_dow_k(hist, wd, win=56):
    """Во сколько раз этот день недели сильнее обычного (по последним 8 неделям)."""
    pool = hist[-win:]
    same = [v for d, v in pool if _fc_dow(d) == wd]
    allv = [v for d, v in pool]
    if not same or not allv:
        return 1.0
    base = _fc_med(allv)
    return (_fc_med(same) / base) if base else 1.0


def _fc_predict(hist, target_date):
    """Прогноз на дату по истории [(дата, выручка)] строго ДО неё."""
    if len(hist) < 21:
        return None
    return _fc_level([v for _, v in hist[-14:]]) * _fc_dow_k(hist, _fc_dow(target_date))


def build_forecast():
    """Прогноз с коротким кэшем: «Главная» и дашборд спрашивают его при каждом открытии,
    а расчёт — несколько походов в базу (2–3 с). Сбрасывается вместе с историей продаж."""
    c = _FORECAST_CACHE
    if c["data"] is not None and (time.time() - c["t"]) < _FORECAST_TTL:
        return c["data"]
    gen = _SALES_GEN[0]
    res = _build_forecast()
    if isinstance(res, dict) and not res.get("error") and gen == _SALES_GEN[0]:
        c["t"], c["data"] = time.time(), res
    return res


def _build_forecast():
    """Прогноз выручки на сегодня и на конец месяца + честная оценка точности.
    Точность считаем бэктестом: прогоняем модель по последним 14 дням, каждый раз
    зная только прошлое, и сравниваем с фактом."""
    h = (sales_history(120) or {}).get("days") or []
    hist = [(r.get("date"), _num(r.get("sales"))) for r in h if r.get("date") and _num(r.get("sales")) > 0]
    hist.sort(key=lambda x: x[0])
    if len(hist) < 21:
        return {"error": "Мало истории для прогноза — нужно хотя бы 3 недели продаж."}

    today = _today_str()
    past = [x for x in hist if x[0] < today]
    so_far = next((v for d, v in hist if d == today), 0.0)

    # --- точность на последних 14 полных днях ---
    errs = []
    for i in range(max(21, len(past) - 14), len(past)):
        d, actual = past[i]
        f = _fc_predict(past[:i], d)
        if f and actual > 0:
            errs.append(abs(f - actual) / actual * 100.0)
    mape = round(sum(errs) / len(errs), 1) if errs else None
    hits = sum(1 for e in errs if e <= 10)

    # --- сегодня: дневная модель, при возможности уточняем по времени суток ---
    daily = _fc_predict(past, today) or 0.0
    method = "по тренду и дню недели"
    fc_today = daily
    share = None
    hour = time.localtime().tm_hour
    if so_far > 0:
        curve = _fc_hour_curve(_fc_dow(today), today)
        # ранним утром доля крошечная — деление на неё даёт дикий разброс
        if curve and curve.get(hour, 0) >= 0.15:
            share = curve[hour]
            fc_today = so_far / share
            method = "по времени суток (%d:00 — обычно %d%% дня)" % (hour, round(share * 100))
    fc_today = max(fc_today, so_far)      # прогноз не может быть меньше уже набранного

    # --- месяц: факт + прогноз на оставшиеся дни ---
    import datetime, calendar as _cal
    d0 = datetime.date.fromisoformat(today)
    mstart = d0.replace(day=1).isoformat()
    m_actual = sum(v for d, v in hist if d >= mstart)
    last_day = _cal.monthrange(d0.year, d0.month)[1]
    rest = 0.0
    virt = list(past)
    for day in range(d0.day + 1, last_day + 1):
        ds = d0.replace(day=day).isoformat()
        p = _fc_predict(virt, ds) or 0.0
        rest += p
        virt.append((ds, p))              # прогноз становится историей для следующего дня
    m_fc = m_actual - so_far + fc_today + rest

    return {
        "today": {
            "date": today,
            "dow": _FC_DOW_RU[_fc_dow(today)],
            "so_far": round(so_far),
            "forecast": round(fc_today),
            "low": round(fc_today * (1 - (mape or 15) / 100.0)),
            "high": round(fc_today * (1 + (mape or 15) / 100.0)),
            "method": method,
            "share_now": round(share * 100) if share else None,
            "hour": hour,
        },
        "month": {
            "actual": round(m_actual),
            "forecast": round(m_fc),
            "days_done": d0.day,
            "days_total": last_day,
        },
        "dow_k": {_FC_DOW_RU[i]: round(_fc_dow_k(past, i), 2) for i in range(7)},
        "accuracy": {"mape": mape, "hits": hits, "n": len(errs)},
        "updated": time.strftime("%d.%m.%Y %H:%M"),
    }


def _day_bounds(date_str):
    """Unix-границы бишкекского дня 'ГГГГ-ММ-ДД' (TZ сервера = Asia/Bishkek)."""
    t0 = int(time.mktime(time.strptime(date_str + " 00:00:00", "%Y-%m-%d %H:%M:%S")))
    return t0, t0 + 86400 - 1

def backfill_sales(days=30, overwrite=False):
    """Докачать историю продаж за прошлые дни из 1С (фильтр from/to, unix-секунды) в
    Supabase sales_daily. Уже сохранённые дни пропускает (если overwrite=False).
    Сегодняшний день не трогает (он копится сам). Возвращает отчёт."""
    if not supa_on():
        return {"error": "База не настроена"}
    have = set()
    have_cnt = {}   # дата → сколько чеков (продажи + возвраты) уже сохранено
    try:
        rows = _supa("GET", "sales_daily",
                     "?company_id=eq.%s&select=date,receipts,returns_count&order=date.desc&limit=400"
                     % _q(COMPANY_ID))
        for r in (rows or []):
            have.add(r.get("date"))
            have_cnt[r.get("date")] = int(_num(r.get("receipts")) + _num(r.get("returns_count")))
    except Exception:
        if overwrite:
            # не знаем, что сохранено, — не рискуем затереть полный день неполным
            return {"saved_count": 0, "saved": [], "skipped": [], "protected": [],
                    "failed": [{"date": "-", "error": "не прочитали sales_daily"}]}
    saved = []; skipped = []; failed = []; protected = []
    today = _today_str()
    for i in range(1, int(days) + 1):
        d = time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400))
        if d >= today:
            continue
        if d in have and not overwrite:
            skipped.append(d); continue
        try:
            f, t = _day_bounds(d)
            s = build_sales(f, t, date_label=d)
            if s.get("total_receipts", 0) <= 0:
                skipped.append(d)        # день без чеков — не сохраняем
            elif s.get("total_receipts", 0) < have_cnt.get(d, 0):
                # 1С отдала МЕНЬШЕ чеков, чем у нас уже сохранено за этот день: у неё пропали
                # чеки (13.11.2026 так пропали куски октября). Полный день неполным не затираем.
                protected.append({"date": d, "onec": s.get("total_receipts", 0),
                                  "saved": have_cnt.get(d, 0)})
            else:
                _save_sales_daily(s)
                saved.append(d)
        except Exception as e:
            failed.append({"date": d, "error": str(e)[:120]})
    return {"saved_count": len(saved), "saved": saved,
            "skipped": skipped, "protected": protected, "failed": failed}


# ====== АНАЛИЗ АССОРТИМЕНТА ПО ЧИСТОЙ ПРИБЫЛИ (ABC по группам) ======
# По запросу владельца: какие позиции оставить в каждой группе. Считаем ТОЛЬКО по
# чистой прибыли и марже продаж — склад/остатки НЕ учитываем. Группа = верхняя
# категория 1С (Носочные, Детская одежда, Обувь...). Тяжёлый расчёт (≈30 запросов
# чеков по дням) — держим снимок в памяти и Supabase (kv_cache), обновляем не чаще
# раза в 6 часов; запрос отвечает мгновенно из снимка.
ASSORT_TTL = 6 * 3600
ASSORT_DAYS = 30
ASSORT_TOPN = 10
# Разрешённые периоды отчёта по продажам (быстрые кнопки): день/неделя/месяц/квартал/год.
ASSORT_PERIODS = (1, 7, 30, 90, 365)
# Снимок держим ОТДЕЛЬНО по каждому периоду (у каждого свой кэш и троттлинг).
_assort_cache = {}   # days -> {"data":..., "t":..., "next":..., "refreshing":False}
_ASSORT_KEEP = 3        # сколько периодов держим в памяти (остальные перечитываются из базы)
def _assort_state(days):
    st = _assort_cache.get(days)
    if st is None:
        st = {"data": None, "t": 0.0, "next": 0.0, "refreshing": False, "used": time.time()}
        _assort_cache[days] = st
        # не копим снимки всех периодов сразу: у давно не открывавшихся выбрасываем данные
        # (сам снимок остаётся в Supabase — при следующем открытии подтянется мгновенно).
        try:
            spare = [(v.get("used", 0), k) for k, v in _assort_cache.items()
                     if k != days and v.get("data") is not None and not v.get("refreshing")]
            spare.sort()
            for _u, k in spare[:max(0, len(spare) - (_ASSORT_KEEP - 1))]:
                _assort_cache[k]["data"] = None
        except Exception:
            pass
    return st
def _assort_kvkey(days):
    # 30 дней — исторический ключ (совместимость с уже сохранённым снимком и ABC/Ассортиментом).
    return "assortment_v1" if days == ASSORT_DAYS else "assortment_v1_d%d" % days
# Обратная совместимость: `_assort` ссылается на состояние периода по умолчанию (30 дней).
_assort = _assort_state(ASSORT_DAYS)

def _cat_top_resolver():
    """Карта category_id → ВЕРХНЯЯ группа (прямой ребёнок корня «Товары»).
    /categories отдаёт PARENT_ID — поднимаемся по дереву до верхней группы.
    Возвращает функцию top(category_id)->название группы (или None)."""
    data = yaros_get("/categories")
    nodes = {}
    for c in data.get("categories", []):
        nodes[c.get("ID")] = {"title": (c.get("TITLE") or "").strip(),
                              "parent": c.get("PARENT_ID") or ""}
    def top(cid):
        seen = set()
        while cid and cid in nodes and cid not in seen:
            seen.add(cid)
            n = nodes[cid]; p = n["parent"]
            # дошли до верхушки: родителя нет, родитель неизвестен, или родитель = корень «Товары»
            if not p or p not in nodes or nodes.get(p, {}).get("title") == "Товары":
                return n["title"] or None
            cid = p
        return None
    return top

def _cat_floor_sub_resolver():
    """Возвращает функцию cid -> (этаж, подкатегория): этаж = верхняя группа (ребёнок
    корня «Товары»), подкатегория = прямой ребёнок этажа на пути от товара к корню.
    Для отчёта по продажам «этаж → категория»."""
    data = yaros_get("/categories")
    nodes = {}
    for c in data.get("categories", []):
        nodes[c.get("ID")] = {"title": (c.get("TITLE") or "").strip(),
                              "parent": c.get("PARENT_ID") or ""}
    def resolve(cid):
        seen = set(); path = []
        while cid and cid in nodes and cid not in seen:
            seen.add(cid); path.append(cid)
            p = nodes[cid]["parent"]
            if not p or p not in nodes or nodes.get(p, {}).get("title") == "Товары":
                floor = nodes[cid]["title"] or None
                # подкатегория = узел на уровень ниже этажа (предыдущий в пути); если товар
                # сам прямой ребёнок этажа — подкатегория = сам этаж
                sub = nodes[path[-2]]["title"] if len(path) >= 2 else floor
                return (floor, sub or floor)
            cid = p
        return (None, None)
    return resolve

def _cat_path_resolver():
    """Возвращает функцию cid -> список названий категорий от ЭТАЖА (верх) до самой
    категории товара включительно. Для разворачиваемого дерева отчёта
    (этаж → категория → подкатегория → …). Например: ['1-этаж','Косметика','Уход']."""
    data = yaros_get("/categories")
    nodes = {}
    for c in data.get("categories", []):
        nodes[c.get("ID")] = {"title": (c.get("TITLE") or "").strip(),
                              "parent": c.get("PARENT_ID") or ""}
    def path(cid):
        seen = set(); chain = []
        while cid and cid in nodes and cid not in seen:
            seen.add(cid)
            if nodes[cid]["title"] == "Товары":
                break
            chain.append(nodes[cid]["title"] or "—")
            par = nodes[cid]["parent"]
            if not par or par not in nodes or nodes.get(par, {}).get("title") == "Товары":
                break
            cid = par
        return list(reversed(chain))
    return path

def _daterange_list(date_from, date_to, cap=400):
    """Список дат 'YYYY-MM-DD' от date_from до date_to включительно (макс. `cap` дней)."""
    import datetime
    a = datetime.date.fromisoformat(str(date_from)[:10])
    b = datetime.date.fromisoformat(str(date_to)[:10])
    if b < a:
        a, b = b, a
    out = []; d = a
    while d <= b and len(out) < cap:
        out.append(d.isoformat()); d += datetime.timedelta(days=1)
    return out

def _margin(rev, profit):
    """Маржа %, только если выручка положительная. При выручке ≤ 0 (товар больше вернули,
    чем продали) процент не имеет смысла (было «−1180%») — отдаём None, фронт пишет «—»."""
    return round(profit / rev * 100) if rev > 0.5 else None

_ASSORT_CHUNK = 16   # ПАМЯТЬ: сколько дней чеков держим в памяти одновременно при сборке периода

def build_assortment(days=ASSORT_DAYS, top_n=ASSORT_TOPN, date_from=None, date_to=None):
    """Аггрегирует прибыль по каждому товару из чеков за последние `days` дней ИЛИ за
    произвольный период date_from…date_to (если заданы). Раскладывает по верхним группам
    1С и берёт топ-`top_n` по чистой прибыли в каждой. Возвраты с минусом. Склад не используется."""
    goods = get_goods()
    top = _cat_top_resolver()
    # карта название товара → category_id (предпочитаем запись с заполненной категорией)
    name2cat = {}
    for g in goods:
        t = (g.get("TITLE") or "").strip()
        if not t:
            continue
        cid = g.get("CATEGORY_ID") or ""
        if t not in name2cat or (cid and not name2cat[t]):
            name2cat[t] = cid
    # список дат: либо произвольный период (календарь), либо последние `days` дней
    if date_from and date_to:
        dates = _daterange_list(date_from, date_to)
        res_from = dates[0] if dates else str(date_from)[:10]
        res_to = dates[-1] if dates else str(date_to)[:10]
    else:
        today = _today_str()
        dates = [today] + [time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400))
                           for i in range(1, days)]
        res_from = dates[-1]; res_to = today
    ndays = len(dates)
    agg = {}
    days_ok = 0; days_fail = 0
    # Тянем дни ПАРАЛЛЕЛЬНО: 1С отдаёт чеки по одному дню (широкий диапазон = HTTP 406),
    # поэтому для квартала/года без потоков было бы слишком долго. Не душим сервер — 8 потоков.
    import concurrent.futures
    def _pull(dd):
        f, t0 = _day_bounds(dd)
        try:
            return yaros_get("/receipts/v2?from=%d&to=%d" % (f, t0)).get("receipts", [])
        except Exception:
            return None
    workers = 8 if ndays > 14 else 4
    # ПАМЯТЬ: тянем и агрегируем чеки ПОРЦИЯМИ по дням (порция = _ASSORT_CHUNK дней), а не
    # весь период разом. Иначе год/квартал = сотни МБ сырых чеков в памяти одновременно → OOM
    # на 512 МБ. Генератор отдаёт дни по одному, удерживая в памяти лишь текущую порцию.
    def _iter_days():
        for _i in range(0, ndays, _ASSORT_CHUNK):
            _chunk = dates[_i:_i + _ASSORT_CHUNK]
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as _ex:
                _recs = list(_ex.map(_pull, _chunk))
            for _pair in zip(_chunk, _recs):
                yield _pair
            _recs = None   # освобождаем порцию перед следующей
    susp = []   # контроль потерь: подозрительные позиции (0 сом / 1 сом / скидка ≥80%)
    # Средний чек по отделам. Чек часто содержит товары нескольких отделов, поэтому
    # считаем «выручка отдела ÷ число чеков, В КОТОРЫХ отдел встретился» — сумма чеков
    # по отделам поэтому больше общего числа чеков, это нормально.
    dept_rev = {}; dept_chk = {}; dept_qty = {}
    day_net = {}   # сумма чеков 1С по дням — для сверки полноты с sales_daily
    for dd, recs in _iter_days():
        if recs is None:
            days_fail += 1
            continue
        days_ok += 1
        for x in recs:
            items = x.get("items", [])
            rtot = _num(x.get("receiptTotal"))
            day_net[dd] = day_net.get(dd, 0.0) + rtot
            # 1С отдаёт возвраты УЖЕ со знаком минус (qty, saleAmount, costPrice, profit —
            # сверено на 1464 возвратах за 120 дней, 13.11.2026). Знак сами НЕ переворачиваем:
            # раньше qty и прибыль возврата умножались на −1 ещё раз, и возврат ПРИБАВЛЯЛСЯ к
            # прибыли и к «продано» (прибыль месяца была завышена на ~6%).
            # Выручку позиции считаем по ФАКТИЧЕСКОЙ сумме чека, разложенной пропорционально:
            # ~2% продаж идут со СКИДКОЙ НА ВЕСЬ ЧЕК (10–50%), которую 1С в строки не пишет
            # (discount=0, saleAmount = прайс), плюс возвраты с бонусами. Деньги = сумма чека.
            # Прибыль = эта выручка − себестоимость (в 1С profit всегда = saleAmount − costPrice):
            # скидка уменьшает прибыль на всю свою сумму (раньше прибыль лишь умножалась на долю).
            isum = sum(_num(it.get("saleAmount")) for it in items)
            factor = (rtot / isum) if abs(isum) > 0.005 else 1.0
            is_sale = not (x.get("operationType") == "Возврат" or rtot < 0)
            seller = (x.get("seller") or "—")
            _depts_here = set()
            for it in items:
                nm = (it.get("name") or "").strip()
                if not nm:
                    continue
                q = _num(it.get("qty"))
                sa = _num(it.get("saleAmount"))
                rev_i = sa * factor
                a = agg.setdefault(nm, {"qty": 0.0, "rev": 0.0, "profit": 0.0})
                a["qty"] += q
                a["rev"] += rev_i
                a["profit"] += rev_i - _num(it.get("costPrice"))
                _cid = name2cat.get(nm, "")
                _d = (top(_cid) if _cid else None) or "— без отдела —"
                dept_rev[_d] = dept_rev.get(_d, 0.0) + rev_i
                dept_qty[_d] = dept_qty.get(_d, 0.0) + q
                _depts_here.add(_d)
                # контроль потерь — только продажи (возвраты не считаем); каждая строка чека
                # (раньше проверялась лишь последняя строка — блок стоял вне цикла по товарам)
                if is_sale:
                    q = q or 1
                    sa = rev_i                             # фактически оплачено (со скидкой на чек)
                    pline = _num(it.get("price")) * q     # прайсовая сумма всей строки
                    unit = (sa / q) if q else sa           # фактическая цена за штуку
                    kind = None
                    if unit < 0.5:        kind = "zero"    # продано по 0 сом
                    elif unit < 1.5:      kind = "one"     # продано по 1 сом
                    elif pline > 0 and sa / pline <= 0.2:  # отдано за ≤20% прайса = скидка ≥80%
                        kind = "big"
                    if kind:
                        susp.append({"date": dd, "cid": name2cat.get(nm, ""), "name": nm,
                                     "qty": int(round(q)), "sale": round(sa),
                                     "cost": round(_num(it.get("costPrice"))),  # уже сумма всей строки
                                     "profit": round(sa - _num(it.get("costPrice"))),
                                     "price": round(pline),
                                     "disc": (round((1 - sa / pline) * 100) if pline > 0 else 0),
                                     "kassa": seller, "kind": kind})
            # чеки считаем только по продажам: возврат не «покупка», он лишь
            # уменьшает выручку (так же считает и KPI дашборда — net ÷ sales_count)
            if is_sale:
                for _d in _depts_here:
                    dept_chk[_d] = dept_chk.get(_d, 0) + 1
    # раскладка по группам
    groups = {}
    for nm, a in agg.items():
        cid = name2cat.get(nm, "")
        grp = (top(cid) if cid else None) or "— без категории —"
        groups.setdefault(grp, []).append({"name": nm, **a})
    tot_profit = sum(a["profit"] for a in agg.values())
    tot_rev = sum(a["rev"] for a in agg.values())
    out_groups = []
    for grp, items in groups.items():
        gp_profit = sum(i["profit"] for i in items)
        gp_rev = sum(i["rev"] for i in items)
        if gp_profit <= 0:
            continue
        items.sort(key=lambda i: -i["profit"])
        top_items = items[:top_n]
        keep_profit = sum(i["profit"] for i in top_items)
        rows = []
        for rank, i in enumerate(top_items, 1):
            ppu = (i["profit"] / i["qty"]) if i["qty"] else 0
            rows.append({
                "rank": rank, "name": i["name"], "qty": round(i["qty"]),
                "revenue": round(i["rev"]), "profit": round(i["profit"]),
                "group_share": round(i["profit"] / gp_profit * 100, 1) if gp_profit else 0,
                "margin": _margin(i["rev"], i["profit"]),
                "profit_per_unit": round(ppu),
            })
        out_groups.append({
            "group": grp, "profit": round(gp_profit), "revenue": round(gp_rev),
            "share": round(gp_profit / tot_profit * 100, 1) if tot_profit else 0,
            "count": len(items), "keep_n": len(top_items),
            "keep_profit_share": round(keep_profit / gp_profit * 100) if gp_profit else 0,
            "top": rows,
        })
    out_groups.sort(key=lambda g: -g["profit"])
    # ПОЛНЫЙ плоский список всех проданных товаров (для поиска по всему ассортименту)
    all_products = []
    for grp, items in groups.items():
        for i in items:
            rev = i["rev"]; pr = i["profit"]
            all_products.append({
                "name": i["name"], "group": grp, "qty": round(i["qty"]),
                "revenue": round(rev), "profit": round(pr),
                "margin": _margin(rev, pr),
                "profit_per_unit": round(pr / i["qty"]) if i["qty"] else 0,
            })
    all_products.sort(key=lambda i: -i["profit"])
    # ОТЧЁТ ПО ПРОДАЖАМ: этаж → категория → выручка + прибыль + маржа
    fsub = _cat_floor_sub_resolver()
    fmap = {}
    for nm, a in agg.items():
        cid = name2cat.get(nm, "")
        floor, sub = fsub(cid) if cid else (None, None)
        floor = floor or "— без категории —"; sub = sub or floor
        fm = fmap.setdefault(floor, {"revenue": 0.0, "profit": 0.0, "qty": 0.0, "cats": {}})
        fm["revenue"] += a["rev"]; fm["profit"] += a["profit"]; fm["qty"] += a["qty"]
        cm = fm["cats"].setdefault(sub, {"revenue": 0.0, "profit": 0.0, "qty": 0.0})
        cm["revenue"] += a["rev"]; cm["profit"] += a["profit"]; cm["qty"] += a["qty"]
    floors = []
    for fl, fm in fmap.items():
        cats = [{"name": k, "revenue": round(v["revenue"]), "profit": round(v["profit"]),
                 "qty": round(v["qty"]),
                 "margin": _margin(v["revenue"], v["profit"])}
                for k, v in fm["cats"].items()]
        cats.sort(key=lambda c: -c["revenue"])
        floors.append({"floor": fl, "revenue": round(fm["revenue"]),
                       "profit": round(fm["profit"]), "qty": round(fm["qty"]),
                       "margin": _margin(fm["revenue"], fm["profit"]),
                       "cats": cats})
    floors.sort(key=lambda f: -f["revenue"])
    # РАЗВОРАЧИВАЕМОЕ ДЕРЕВО: этаж → категория → подкатегория → … → товары (для отчёта).
    cpath = _cat_path_resolver()
    troot = {"children": {}, "items": [], "revenue": 0.0, "profit": 0.0, "qty": 0.0}
    for nm, a in agg.items():
        cid = name2cat.get(nm, "")
        p = (cpath(cid) if cid else []) or ["— без категории —"]
        node = troot
        for seg in p:
            ch = node["children"].get(seg)
            if not ch:
                ch = {"children": {}, "items": [], "revenue": 0.0, "profit": 0.0, "qty": 0.0}
                node["children"][seg] = ch
            node = ch
            node["revenue"] += a["rev"]; node["profit"] += a["profit"]; node["qty"] += a["qty"]
        node["items"].append({"name": nm, "rev": a["rev"], "profit": a["profit"], "qty": a["qty"]})
    def _ser_node(name, n):
        kids = [_ser_node(k, v) for k, v in n["children"].items()]
        kids.sort(key=lambda x: -x["revenue"])
        items = sorted(n["items"], key=lambda i: -i["profit"])[:15]
        return {"name": name,
                "revenue": round(n["revenue"]), "profit": round(n["profit"]), "qty": round(n["qty"]),
                "margin": _margin(n["revenue"], n["profit"]),
                "children": kids,
                "items": [{"name": i["name"], "revenue": round(i["rev"]), "profit": round(i["profit"]),
                           "qty": round(i["qty"]),
                           "margin": _margin(i["rev"], i["profit"])} for i in items]}
    tree = [_ser_node(k, v) for k, v in troot["children"].items()]
    tree.sort(key=lambda x: -x["revenue"])
    # ── КОНТРОЛЬ ПОТЕРЬ: агрегируем подозрительные позиции (сам считается из чеков) ──
    def _leafcat(cid):
        pp = (cpath(cid) if cid else [])
        return (pp[-1] if pp else None) or "— без категории —"
    au_kinds = {"zero": {"pos": 0, "qty": 0, "cost": 0, "loss": 0},
                "one":  {"pos": 0, "qty": 0, "cost": 0, "loss": 0},
                "big":  {"pos": 0, "qty": 0, "cost": 0, "loss": 0}}
    au_cat = {}; au_kassa = {}; au_date = {}; au_rows = []
    for s in susp:
        k = s["kind"]; ak = au_kinds[k]
        ak["pos"] += 1; ak["qty"] += s["qty"]; ak["cost"] += s["cost"]; ak["loss"] += s["profit"]
        cat = _leafcat(s["cid"])
        c = au_cat.setdefault(cat, {"pos": 0, "qty": 0, "cost": 0, "loss": 0})
        c["pos"] += 1; c["qty"] += s["qty"]; c["cost"] += s["cost"]; c["loss"] += s["profit"]
        ks = au_kassa.setdefault(s["kassa"], {"pos": 0, "cost": 0, "loss": 0})
        ks["pos"] += 1; ks["cost"] += s["cost"]; ks["loss"] += s["profit"]
        dtd = au_date.setdefault(s["date"], {"pos": 0, "cost": 0, "loss": 0})
        dtd["pos"] += 1; dtd["cost"] += s["cost"]; dtd["loss"] += s["profit"]
        au_rows.append({"date": s["date"], "cat": cat, "name": s["name"], "qty": s["qty"],
                        "price": s["price"], "sale": s["sale"], "cost": s["cost"],
                        "profit": s["profit"], "disc": s["disc"], "kassa": s["kassa"], "kind": k})
    au_total = {"pos": len(susp),
                "qty":  sum(v["qty"]  for v in au_kinds.values()),
                "cost": sum(v["cost"] for v in au_kinds.values()),
                "loss": sum(v["loss"] for v in au_kinds.values())}
    au_rows.sort(key=lambda r: (-r["cost"], r["date"]))
    AU_CAP = 1500
    audit = {
        "kinds": au_kinds, "total": au_total,
        "by_cat":   sorted(({"cat": k, **v}   for k, v in au_cat.items()),   key=lambda x: -x["cost"]),
        "by_kassa": sorted(({"kassa": k, **v} for k, v in au_kassa.items()), key=lambda x: -x["pos"]),
        "by_date":  sorted(({"date": k, **v}  for k, v in au_date.items()),  key=lambda x: x["date"]),
        "rows": au_rows[:AU_CAP], "rows_total": len(au_rows), "rows_capped": len(au_rows) > AU_CAP,
    }
    by_dept = sorted(
        ({"name": d, "revenue": round(r), "receipts": dept_chk.get(d, 0),
          "qty": int(round(dept_qty.get(d, 0))),
          "avg_check": round(r / dept_chk[d]) if dept_chk.get(d) else 0,
          "per_day": round(r / ndays) if ndays else 0,
          "checks_per_day": round(dept_chk.get(d, 0) / ndays, 1) if ndays else 0}
         for d, r in dept_rev.items()),
        key=lambda x: -x["revenue"])
    # ── СВЕРКА ПОЛНОТЫ: 1С иногда «теряет» чеки прошлых дней (13.11.2026 у неё пропали
    # куски 8, 16–19, 23, 24 октября, хотя в те дни Штурвал их видел). Отчёт строится из 1С
    # живьём, поэтому сравниваем сумму чеков 1С за каждый завершённый день с сохранённым
    # итогом дня (sales_daily) и честно показываем дни, где 1С отдала заметно меньше.
    gaps = []
    if supa_on() and dates:
        try:
            _today = _today_str()
            _rows = _supa("GET", "sales_daily",
                          "?company_id=eq.%s&date=gte.%s&date=lte.%s&select=date,sales"
                          % (_q(COMPANY_ID), _q(min(dates)), _q(max(dates))))
            for _r in (_rows or []):
                _dd = _r.get("date"); _db = _num(_r.get("sales"))
                if not _dd or _dd >= _today or _db <= 0:
                    continue
                _oc = day_net.get(_dd, 0.0)
                if _oc < _db * 0.97 - 1000:
                    gaps.append({"date": _dd, "onec": round(_oc), "saved": round(_db),
                                 "missing": round(_db - _oc)})
            gaps.sort(key=lambda g: g["date"])
        except Exception:
            gaps = []
    res = {
        "period_days": ndays, "top_n": top_n,
        "from": res_from, "to": res_to,
        "gaps": gaps, "gaps_missing": sum(g["missing"] for g in gaps),
        "total_revenue": round(tot_rev), "total_profit": round(tot_profit),
        "avg_margin": round(tot_profit / tot_rev * 100, 1) if tot_rev else 0,
        "total_products": len(agg), "days_ok": days_ok, "days_fail": days_fail,
        "groups": out_groups,
        "all_products": all_products,
        "floors": floors,
        "tree": tree,
        "by_dept": by_dept,
        "audit": audit,
        "generated_ts": int(time.time()),
        "updated": time.strftime("%d.%m.%Y %H:%M"),
    }
    agg = None; susp = None   # промежуточные структуры больше не нужны
    import gc; gc.collect()   # вернуть память после тяжёлой сборки (особенно год/квартал)
    return res

def _assort_refresh(days=ASSORT_DAYS, force=False):
    """Пересчитывает снимок ассортимента за период `days` (тяжело — по 1 запросу к 1С
    на каждый день, параллельно). У каждого периода свой кэш и троттлинг: не чаще раза
    в ASSORT_TTL. При сбое — повтор через 30 мин."""
    st = _assort_state(days)
    if st["refreshing"]:
        return
    if not force and time.time() < st.get("next", 0):
        return
    st["refreshing"] = True
    try:
        r = build_assortment(days)
        st["data"] = _zput(r)          # в памяти держим сжатым — снимок весит в разы меньше
        st["t"] = time.time()
        st["next"] = time.time() + ASSORT_TTL
        kv_save(_assort_kvkey(days), r)
        del r
    except Exception:
        st["next"] = time.time() + 1800
    finally:
        st["refreshing"] = False
        _mem_release()                 # расчёт съедает много временных объектов — отдаём память ОС

# Поля отчёта, которые нужны карточке «Средний чек по отделам» на дашборде (/api/assortment?part=dept)
_ASSORT_DEPT_KEYS = ("by_dept", "from", "to", "period_days", "computing", "error", "stale",
                     "updated", "generated_ts")

def get_assortment(days=ASSORT_DAYS):
    """Мгновенно отдаёт снимок анализа/отчёта за период `days` из памяти/базы. Если
    устарел — пересчитывает ФОНОМ, не задерживая ответ. Самый первый раз (снимка нигде
    нет) — запускает расчёт в фоне и просит обновить через минуту."""
    try:
        days = int(days)
    except Exception:
        days = ASSORT_DAYS
    if days not in ASSORT_PERIODS:
        days = ASSORT_DAYS
    st = _assort_state(days)
    st["used"] = time.time()
    d = _zget(st["data"])
    if d is None:
        d = kv_load(_assort_kvkey(days))
        if d:
            st["data"] = _zput(d)
            st["t"] = d.get("generated_ts", 0)
            # снимок из базы — фоновый рефреш сам решит по next (сейчас 0 → обновит)
    if d is None:
        # снимка нет нигде — считаем в фоне, чтобы не держать запрос (год = сотни запросов к 1С)
        if not st["refreshing"]:
            threading.Thread(target=_assort_refresh, kwargs={"days": days, "force": True}, daemon=True).start()
        return {"computing": True, "period_days": days, "groups": [], "floors": [], "tree": [],
                "error": "Идёт расчёт за выбранный период — обновите страницу через минуту."}
    if "audit" not in d or "gaps" not in d:   # «gaps» — с v6.0.3 (исправлены возвраты)
        st["next"] = 0   # снимок старого формата (без «Контроля потерь») — пересчитать сейчас
    if time.time() >= st.get("next", 0) and not st["refreshing"]:
        threading.Thread(target=_assort_refresh, kwargs={"days": days}, daemon=True).start()
    out = dict(d)
    age = time.time() - (d.get("generated_ts") or 0)
    if age > ASSORT_TTL * 2:      # снимок заметно устарел (1С долго не отвечала)
        out["stale"] = True
    return out

# ── Произвольный период (календарь) во вкладке «Ассортимент»/«Отчёт» ──
_assort_range_cache = {}   # "from_to" -> {"data":..., "t":..., "refreshing":False}
_ASSORT_RANGE_MAX = 400    # предел размаха периода в днях
_ASSORT_RANGE_KEEP = 3     # держим в памяти только последние N снимков произвольных периодов (экономия RAM)

def get_assortment_range(date_from, date_to):
    """Ассортимент/отчёт за произвольный период. Считает ФОНОМ (как get_assortment):
    первый запрос отдаёт {computing:true}, фронт перезапрашивает. Свой кэш по ключу
    'from_to', TTL как у остальных снимков."""
    import datetime
    try:
        a = datetime.date.fromisoformat(str(date_from)[:10])
        b = datetime.date.fromisoformat(str(date_to)[:10])
    except Exception:
        return {"error": "Неверные даты периода.", "groups": [], "floors": [], "tree": []}
    if b < a:
        a, b = b, a
    if (b - a).days + 1 > _ASSORT_RANGE_MAX:
        return {"error": "Слишком большой период (максимум %d дней)." % _ASSORT_RANGE_MAX,
                "groups": [], "floors": [], "tree": []}
    df, dt = a.isoformat(), b.isoformat()
    key = df + "_" + dt
    st = _assort_range_cache.setdefault(key, {"data": None, "t": 0, "refreshing": False})
    # НЕ копим память: снимки произвольных периодов тяжёлые (тысячи товаров) — держим
    # только последние N, вытесняя самые старые (кроме текущего и считающихся сейчас).
    if len(_assort_range_cache) > _ASSORT_RANGE_KEEP:
        drop = sorted((k for k, v in _assort_range_cache.items()
                       if k != key and not v.get("refreshing")),
                      key=lambda k: _assort_range_cache[k].get("t", 0))
        for k in drop[:len(_assort_range_cache) - _ASSORT_RANGE_KEEP]:
            _assort_range_cache.pop(k, None)
    fresh = st["data"] is not None and (time.time() - st["t"]) < ASSORT_TTL
    if not fresh and not st["refreshing"]:
        st["refreshing"] = True
        def _job():
            try:
                st["data"] = _zput(build_assortment(date_from=df, date_to=dt))
                st["t"] = time.time()
            except Exception:
                pass
            finally:
                st["refreshing"] = False
                _mem_release()
        threading.Thread(target=_job, daemon=True).start()
    _cur = _zget(st["data"])
    if _cur is not None:
        out = dict(_cur)
        if not fresh:
            out["stale"] = True   # показываем прошлый расчёт, новый считается фоном
        return out
    return {"computing": True, "period_days": (b - a).days + 1, "from": df, "to": dt,
            "groups": [], "floors": [], "tree": [],
            "error": "Идёт расчёт за выбранный период — обновите через минуту."}


# ====== ИИ-ПОМОЩНИК МАГАЗИНА (Anthropic Claude) ======
AI_SYSTEM = (
    "Ты — деловой ИИ-помощник магазина «Бизмарт» (товары для дома, Кыргызстан). "
    "Отвечай ТОЛЬКО на вопросы про этот магазин: товары, остатки, цены, продажи, "
    "клиенты, переписки, воронка, сотрудники, финансы, маркетинг этого бизнеса. "
    "Если вопрос не про магазин (погода, политика, общие темы) — вежливо откажись "
    "одной фразой и предложи спросить про магазин. "
    "Валюта — сом (KGS), НЕ тенге и НЕ рубли. Отвечай по-русски, кратко и по делу, "
    "с конкретными цифрами из данных ниже. Если данных не хватает — честно скажи. "
    "Когда уместно — давай практичные рекомендации владельцу."
)

def _ai_context(crm, want_chats):
    """Собирает сводку по магазину для ИИ из 1С, amoCRM, чатов и CRM."""
    parts = []
    try:
        inv = cached("inventory", 120, build_inventory)
        parts.append("СКЛАД (1С): позиций {}, в наличии {}, штук {}, склад в рознице {} сом, "
                     "себестоимость {} сом, потенц. наценка {} сом.".format(
            inv.get("total_sku"), inv.get("in_stock"), inv.get("total_units"),
            inv.get("retail_value"), inv.get("cost_value"), inv.get("margin_value")))
        cv = ", ".join("{} ({} сом)".format(c["title"], c["value"]) for c in (inv.get("cats_value") or [])[:8])
        cu = ", ".join("{} ({} шт)".format(c["title"], c["units"]) for c in (inv.get("cats_units") or [])[:8])
        parts.append("Категории по стоимости: " + cv)
        parts.append("Категории по количеству: " + cu)
        low = inv.get("low") or []
        parts.append("Товаров на исходе (1-3 шт): {}.".format(len(low)))
    except Exception as e:
        parts.append("Склад (1С): данные недоступны (%s)." % e)
    try:
        ov = get_overview()
        per = (ov.get("periods") or {})
        for k, lbl in (("today", "сегодня"), ("week", "неделя"), ("month", "месяц")):
            p = per.get(k) or {}
            parts.append("amoCRM {}: сделок {}, сумма {} сом.".format(lbl, p.get("count"), p.get("sum")))
    except Exception:
        pass
    try:
        dist = {}
        for st in _chat_stages.values():
            dist[st] = dist.get(st, 0) + 1
        if dist:
            parts.append("Авто-воронка по перепискам: " + ", ".join("{}: {}".format(k, v) for k, v in dist.items()))
    except Exception:
        pass
    if isinstance(crm, dict):
        parts.append("CRM (наша): " + json.dumps(crm, ensure_ascii=False))
    if want_chats:
        try:
            res = chatplace_call("chats_list", {"limit": 12})
            items = res.get("items", []) if isinstance(res, dict) else []
            samples = []
            for it in items[:12]:
                cid = it.get("id")
                if not cid:
                    continue
                m = build_chat_messages(cid).get("msgs", [])[-6:]
                txt = " | ".join(("клиент: " if x["t"] == "in" else "мы: ") + x["x"] for x in m)
                if txt:
                    samples.append("[{}] {}".format(it.get("clientName", "клиент"), txt[:400]))
            if samples:
                parts.append("ОБРАЗЦЫ ПЕРЕПИСОК (последние сообщения):\n" + "\n".join(samples))
        except Exception:
            pass
    return "\n".join(parts)

import re as _re
_AI_STOP = set("сколько скольк сколка товар товара товаров товары позиц позиция позиции есть мне мои моих "
               "для это эта этот отдел отделе отдела категория категории магазин магазине покажи показать "
               "какой какие какая что где когда сейчас всего вот про над под при как нам наш наша "
               "штук шт сом сума сумма деньги денег было будет".split())

def _money(n):
    try:
        n = int(round(float(n)))
    except Exception:
        return str(n)
    return "{:,}".format(n).replace(",", " ")

def ai_local_answer(question, crm):
    """Бесплатный режим: отвечает по данным магазина без ИИ-движка."""
    q = (question or "").lower()
    crm = crm if isinstance(crm, dict) else {}
    inv, ov = {}, {}
    try:
        inv = cached("inventory", 120, build_inventory)
    except Exception:
        pass
    try:
        ov = get_overview()
    except Exception:
        pass
    has = lambda *ws: any(w in q for w in ws)
    period = "week"
    if has("сегодня", "за день"):
        period = "today"
    elif has("месяц"):
        period = "month"
    plabel = {"today": "сегодня", "week": "за неделю", "month": "за месяц"}[period]

    is_top = has("топ", "популярн", "ходов", "больше всего", "лучшие", "хит")
    # 1) Категории / отдел / «сколько товаров»
    if not is_top and has("товар", "позиц", "ассортимент", "отдел", "категор", "наличии"):
        cats = inv.get("all_cats") or []
        qwords = [w for w in _re.findall(r"[а-яёa-z]+", q) if len(w) >= 3 and w not in _AI_STOP]
        matched = []
        for c in cats:
            tw = [w for w in _re.findall(r"[а-яёa-z]+", c["title"].lower()) if len(w) >= 3]
            if any((qw[:4] in t or t[:4] in qw) for qw in qwords for t in tw):
                matched.append(c)
        if matched:
            matched = sorted(matched, key=lambda c: -c["count"])[:15]
            tc = sum(c["count"] for c in matched); tu = sum(c["units"] for c in matched)
            lines = ["Нашёл по твоему запросу — всего {} позиций ({} шт на складе):".format(tc, tu)]
            lines += ["• {} — {} поз., {} шт".format(c["title"], c["count"], c["units"]) for c in matched]
            return "\n".join(lines)
        if has("сколько", "всего", "общее"):
            return ("Всего в каталоге 1С: {} позиций, в наличии {}, штук на складе {}. "
                    "Уточни отдел/категорию (например: «сколько в мужской обуви») — посчитаю точнее."
                    ).format(inv.get("total_sku"), inv.get("in_stock"), inv.get("total_units"))

    # 2) На исходе / пополнить
    if has("исход", "заканч", "пополн", "мало остал", "остаток мал", "дефицит"):
        low = inv.get("low") or []
        sample = low[:15]
        lines = ["⚠️ На исходе (остаток 1–3 шт): {} позиций.".format(len(low))]
        lines += ["• {} — {} шт ({})".format(x["title"], x["qty"], x.get("category", "")) for x in sample]
        if len(low) > len(sample):
            lines.append("…и ещё {}. В разделе «Товары» можно отфильтровать по категории.".format(len(low) - len(sample)))
        return "\n".join(lines)

    # 3) Продажи / выручка / сумма
    if has("продаж", "выручк", "сумм", "оборот", "заработал", "доход"):
        out = []
        p = (ov.get("periods") or {}).get(period) or {}
        if p:
            out.append("amoCRM {}: сделок {}, сумма {} сом.".format(plabel, p.get("count"), _money(p.get("sum"))))
        if crm.get("paid_count") is not None:
            out.append("Наша CRM: оплачено {} сделок на {} сом.".format(crm.get("paid_count"), _money(crm.get("paid_sum"))))
        return "\n".join(out) if out else "Пока нет данных по продажам за этот период."

    # 4) Заявки / лиды
    if has("заявк", "лид", "обращен", "написал"):
        bs = crm.get("by_stage") or {}
        out = ["Новых заявок (необработанных): {}.".format(crm.get("new_leads", 0))]
        if bs:
            out.append("По стадиям: " + ", ".join("{}: {}".format(k, v) for k, v in bs.items() if v))
        return "\n".join(out)

    # 5) Отказы / почему сливаются
    if has("отказ", "сливают", "сливаются", "уход", "теряем", "почему не", "возраж", "бросают"):
        rr = crm.get("reject_reasons") or {}
        if rr:
            top = sorted(rr.items(), key=lambda i: -i[1])
            lines = ["Причины отказов (из CRM):"] + ["• {} — {}".format(k, v) for k, v in top]
            lines.append("\n💡 Для глубокого разбора переписок («почему именно сливаются») нужен ИИ-движок — "
                         "скажи, когда захочешь подключить ключ Anthropic.")
            return "\n".join(lines)
        return ("Пока нет отмеченных отказов в CRM. Глубокий разбор переписок (почему клиенты уходят) "
                "умеет полноценный ИИ — подключается ключом Anthropic.")

    # 6) Топ / популярные / больше всего
    if is_top:
        if has("деньг", "стоимост", "выручк", "сумм", "прибыл"):
            cv = inv.get("cats_value") or []
            return "Категории, где больше всего денег:\n" + "\n".join(
                "• {} — {} сом ({} шт)".format(c["title"], _money(c["value"]), c["units"]) for c in cv[:8])
        cu = inv.get("cats_units") or []
        return "Категории, где больше всего товара (по количеству):\n" + "\n".join(
            "• {} — {} шт".format(c["title"], c["units"]) for c in cu[:8])

    # 7) Склад / стоимость / себестоимость / наценка
    if has("склад", "стоимост", "себестоим", "наценк", "маржа", "капитал"):
        return ("Склад (1С): {} позиций, {} шт в наличии.\n"
                "Стоимость в рознице: {} сом\nСебестоимость: {} сом\nПотенц. наценка: {} сом."
                ).format(inv.get("total_sku"), inv.get("total_units"),
                         _money(inv.get("retail_value")), _money(inv.get("cost_value")),
                         _money(inv.get("margin_value")))

    # Не распознал — подсказываем возможности
    return ("Я отвечаю по данным магазина. Спроси, например:\n"
            "• «сколько товаров в мужской обуви»\n• «что на исходе»\n"
            "• «сколько продаж за неделю»\n• «сколько новых заявок»\n"
            "• «причины отказов»\n• «топ категорий по деньгам»\n• «стоимость склада»\n\n"
            "💬 Свободный диалог и анализ переписок включатся, когда подключим ИИ-движок (ключ Anthropic).")

AI_SYSTEM_RENT = (
    "Ты — деловой ИИ-помощник компании по АРЕНДЕ АВТО (прокат). "
    "Отвечай ТОЛЬКО про этот прокат: машины и парк, аренды, выручка, прибыль, долги клиентов, "
    "расходы, сдано руководителю, загрузка машин, какая машина выгоднее, клиенты, аналитика. "
    "Если вопрос не про прокат (погода, политика, общее) — вежливо откажись одной фразой и предложи спросить про аренду. "
    "Валюта — сом (KGS). Отвечай по-русски, кратко и по делу, с конкретными цифрами из данных ниже. "
    "Если данных не хватает — честно скажи. Когда уместно — давай практичные советы владельцу проката."
)

def _ai_context_rent(company):
    """Сводка по прокату для ИИ (из rent_build данной компании)."""
    try:
        b = rent_build(None, company)
    except Exception:
        return "Нет данных по аренде."
    s = b.get("summary", {}); d = b.get("data", {})
    parts = ["ИТОГО: выручка(касса) {} сом, прибыль {} сом, расходы {} сом, долги клиентов {} сом, "
             "сдано руководителю {} сом, остаток прибыли {} сом.".format(
        s.get("revenue"), s.get("profit"), s.get("expenses"), s.get("debts"), s.get("handed"), s.get("balance")),
        "Парк: всего {}, свободно {}, в аренде {}, на ремонте {}. Аренд {}, активных {}. "
        "Средний чек {} сом, средняя длительность {} дн, маржа {}.".format(
        s.get("cars_total"), s.get("cars_free"), s.get("cars_rented"), s.get("cars_repair"),
        s.get("rentals_total"), s.get("rentals_active"), s.get("avg_check"), s.get("avg_days"), s.get("margin"))]
    ca = d.get("caranalysis") or []
    if ca:
        parts.append("По машинам (прибыль): " + "; ".join("%s — %s сом" % (c["model"], c["profit"]) for c in ca[:8]))
    months = d.get("months") or []
    if months:
        parts.append("По месяцам: " + "; ".join("%s: выр %s, приб %s" % (m["month"], m["revenue"], m["profit"]) for m in months[:6]))
    cl = d.get("clients") or []
    if cl:
        parts.append("Топ клиентов: " + "; ".join("%s (%s аренд, %s сом, долг %s)" % (c["name"], c["count"], c["revenue"], c["debt"]) for c in cl[:6]))
    return "\n".join(parts)

def ai_local_rent(question, company):
    """Бесплатный режим для проката: ответы по данным аренды без ИИ-движка (без токенов)."""
    q = (question or "").lower()
    try:
        b = rent_build(None, company)
    except Exception:
        return "Пока не могу получить данные по аренде — попробуй позже."
    s = b.get("summary", {}); d = b.get("data", {})
    has = lambda *ws: any(w in q for w in ws)
    ca = d.get("caranalysis") or []
    cl = d.get("clients") or []
    months = d.get("months") or []
    _cy, _cm = _cur_month().split("-")
    cur_m = next((m for m in months if m["month"] == "%s %s" % (RENT_MONTHS_RU[int(_cm)], _cy)), months[0] if months else None)
    if has("выгодн", "больше всего", "лучш", "топ", "прибыльн", "зарабат") and ca:
        return "\n".join(["🏆 Самые прибыльные машины:"] +
            ["• %s — прибыль %s сом (выручка %s, маржа %s)" % (c["model"], c["profit"], c["revenue"], c["margin"]) for c in ca[:5]])
    if has("долг", "долж", "задолж", "не заплат", "недоплат", "кто не "):
        deb = [c for c in cl if c.get("_debt", 0) > 0]
        if not deb:
            return "Долгов клиентов нет 👍 (итого долгов: %s сом)." % s.get("debts", "0")
        return "\n".join(["📕 Должники (итого %s сом):" % s.get("debts", "0")] +
            ["• %s%s — %s сом" % (c["name"], (" " + c["phone"]) if c["phone"] else "", c["debt"]) for c in deb[:15]])
    if has("свобод", "простаив", "простой", "доступн"):
        free = [c for c in (d.get("cars") or []) if "свобод" in (c.get("status") or "").lower()]
        head = "🅿️ Свободно: %s из %s машин." % (s.get("cars_free"), s.get("cars_total"))
        return "\n".join([head] + ["• %s" % c.get("model") for c in free[:20]]) if free else head
    if has("заработал", "выручк", "прибыл", "доход", "касса", "оборот", "сколько денег"):
        if has("месяц") and cur_m:
            return "За %s: выручка %s сом, расходы %s, прибыль %s (маржа %s)." % (cur_m["month"], cur_m["revenue"], cur_m["expenses"], cur_m["profit"], cur_m["margin"])
        return "ИТОГО: выручка (касса) %s сом, прибыль %s, расходы %s, остаток %s. Долги клиентов %s." % (s.get("revenue"), s.get("profit"), s.get("expenses"), s.get("balance"), s.get("debts"))
    if has("клиент", "арендатор", "кто брал"):
        if not cl:
            return "Пока нет клиентов с именем/телефоном."
        return "\n".join(["🧑 Топ клиентов:"] +
            ["• %s — %s аренд, %s сом%s" % (c["name"], c["count"], c["revenue"], (", долг " + c["debt"]) if c.get("_debt", 0) > 0 else "") for c in cl[:8]])
    if has("динамик", "рост", "по месяц", "помесяч"):
        return "\n".join(["📅 По месяцам:"] + ["• %s — выручка %s, прибыль %s" % (m["month"], m["revenue"], m["profit"]) for m in months[:8]])
    if has("машин", "парк", "авто"):
        return "🚗 Парк: всего %s, в аренде %s, свободно %s, на ремонте %s. Аренд %s, активных %s." % (s.get("cars_total"), s.get("cars_rented"), s.get("cars_free"), s.get("cars_repair"), s.get("rentals_total"), s.get("rentals_active"))
    return ("📊 Кратко по прокату: выручка %s сом, прибыль %s, машин %s (в аренде %s), долги клиентов %s.\n"
            "Спроси: «какая машина выгоднее?», «кто должен денег?», «сколько заработали в этом месяце?», «какие машины простаивают?»."
            ) % (s.get("revenue"), s.get("profit"), s.get("cars_total"), s.get("cars_rented"), s.get("debts"))

def ai_answer(question, crm, history, user=None):
    # БЕСПЛАТНЫЙ режим: отвечаем локально по данным компании, БЕЗ обращения к платному ИИ (токены не тратятся).
    co = (user or {}).get("company") or COMPANY_ID
    if co != COMPANY_ID:
        return {"free_mode": True, "answer": ai_local_rent(question, co)}
    return {"free_mode": True, "answer": ai_local_answer(question, crm)}


# ====== БАЗА ДАННЫХ (Supabase / Postgres, REST API) ======
from urllib.parse import quote as _q, unquote as _unq, parse_qs as _parse_qs

# COMPANY_ID определён выше (перед load_users) — компания по умолчанию для bizmart

def supa_on():
    return bool(CFG.get("SUPABASE_URL") and CFG.get("SUPABASE_KEY"))

def kv_save(key, value):
    """Сохранить последний удачный снимок (склад/продажи) в базу — чтобы пережить и
    сбой 1С, и перезапуск сервера."""
    if not supa_on():
        return
    try:
        _supa("POST", "kv_cache", "?on_conflict=k", {"k": key, "v": value})
    except Exception:
        pass

def kv_load(key):
    if not supa_on():
        return None
    try:
        rows = _supa("GET", "kv_cache", "?k=eq.%s&select=v" % _q(key))
        return rows[0]["v"] if rows else None
    except Exception:
        return None

def _supa(method, table, params="", body=None):
    """Запрос к Supabase REST (PostgREST). Секретный ключ обходит RLS (полный доступ)."""
    base = CFG.get("SUPABASE_URL", "").rstrip("/")
    key = CFG.get("SUPABASE_KEY", "")
    url = base + "/rest/v1/" + table + params
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"apikey": key, "Authorization": "Bearer " + key,
               "Content-Type": "application/json", "User-Agent": "Shturval/1.0"}
    if method in ("POST", "PATCH", "PUT"):
        headers["Prefer"] = "return=representation,resolution=merge-duplicates"
    if method == "GET":
        # чтение просим сжатым: JSON ужимается в 5–10 раз (расходы 230 КБ → 19 КБ), ответ быстрее
        headers["Accept-Encoding"] = "gzip"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            txt = raw.decode("utf-8")
            return json.loads(txt) if txt.strip() else []
    except urllib.error.HTTPError as e:
        # тело ошибки тоже могло прийти сжатым — отдаём дальше уже распакованным, как раньше
        try:
            enc = (e.headers.get("Content-Encoding") or "").lower() if e.headers is not None else ""
        except Exception:
            enc = ""
        if enc != "gzip":
            raise
        try:
            eb = gzip.decompress(e.read())
        except Exception:
            eb = b""
        import io
        raise urllib.error.HTTPError(e.url, e.code, e.msg, e.headers, io.BytesIO(eb))

def _supa_all(table, params, page=1000, cap=200000):
    """GET ВСЕХ строк. Supabase (PostgREST) отдаёт за запрос не больше 1000 строк и остальное
    молча отрезает, даже при limit=10000 — так из «Финансов» пропали расходы июня–июля 2026
    (в базе 1431 расход). Берём страницами limit/offset. В params обязателен order= по
    уникальному ключу (иначе страницы плавают)."""
    out, off = [], 0
    sep = "&" if "?" in params else "?"
    while True:
        rows = _supa("GET", table, "%s%slimit=%d&offset=%d" % (params, sep, page, off)) or []
        out.extend(rows)
        if len(rows) < page or off >= cap:
            break
        off += page
    return out

def _inbox_save(table, row, retries=2):
    """Сохранить сообщение (ig_inbox / wa_inbox) в БД с повторами. Если после повторов
    не удалось — кладём в постоянный журнал inbox_errors и печатаем предупреждение,
    чтобы сообщение не пропало БЕЗ СЛЕДА при сбое Supabase. Возвращает True при успехе."""
    last = ""
    for i in range(max(1, retries)):
        try:
            _supa("POST", table, "", row)
            return True
        except Exception as e:
            last = str(e)
            if i + 1 < retries:
                time.sleep(0.5)
    try:
        buf = kv_load("inbox_errors") or []
        if not isinstance(buf, list):
            buf = []
        buf.insert(0, {"t": int(time.time()), "table": table, "from": row.get("sender_id"),
                       "mid": row.get("mid", ""), "text": (row.get("text") or "")[:200],
                       "err": last[:200], "row": row})
        kv_save("inbox_errors", buf[:100])
    except Exception:
        pass
    print("[inbox] WARN: не удалось сохранить в %s после %d попыток: %s" % (table, retries, last))
    return False

def _supa_upload(raw, content_type, name, folder="receipts"):
    """Загрузить файл (байты) в Supabase Storage (бакет receipts) и вернуть публичный URL.
    Путь: {company_id}/{unix}_{безопасное_имя}. Возвращает '' при неудаче."""
    base = CFG.get("SUPABASE_URL", "").rstrip("/")
    key = CFG.get("SUPABASE_KEY", "")
    if not base or not key:
        return ""
    safe = _re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "file"))[-60:] or "file"
    path = "%s/%s_%s" % (COMPANY_ID, int(time.time()), safe)
    url = base + "/storage/v1/object/" + folder + "/" + _q(path)
    req = urllib.request.Request(url, data=raw, method="POST", headers={
        "apikey": key, "Authorization": "Bearer " + key,
        "Content-Type": content_type or "application/octet-stream",
        "x-upsert": "true", "User-Agent": "Shturval/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()
    return base + "/storage/v1/object/public/" + folder + "/" + _q(path)

# ====== ЗАРПЛАТА / КАДРЫ ======
# Хранение: Supabase (постоянно). Файл — резервный вариант, если база не настроена.
PAYROLL_FILE = os.path.join(HERE, "payroll.json")

def _payroll_load():
    try:
        return json.load(open(PAYROLL_FILE, encoding="utf-8"))
    except Exception:
        return {}

PAYROLL = _payroll_load()

def _payroll_save():
    try:
        json.dump(PAYROLL, open(PAYROLL_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass

def payroll_upsert(rec):
    """Сохранить запись зарплаты: в Supabase (постоянно) или в файл (резерв)."""
    if supa_on():
        try:
            r = dict(rec); r.setdefault("company_id", COMPANY_ID); r.pop("updated_at", None)
            _supa("POST", "payroll", "?on_conflict=company_id,name,month", r)
            return
        except Exception:
            try:   # вдруг колонка days ещё не добавлена — сохраним без неё
                r2 = dict(rec); r2.setdefault("company_id", COMPANY_ID)
                r2.pop("updated_at", None); r2.pop("days", None)
                _supa("POST", "payroll", "?on_conflict=company_id,name,month", r2)
                return
            except Exception:
                pass
    _payroll_save()

def _cur_month():
    lt = time.localtime(); return "%04d-%02d" % (lt.tm_year, lt.tm_mon)

def _today_str():
    lt = time.localtime(); return "%04d-%02d-%02d" % (lt.tm_year, lt.tm_mon, lt.tm_mday)

def payroll_rec(name, company=None):
    """Запись зарплаты сотрудника за текущий месяц (помесячно). Источник — Supabase."""
    m = _cur_month(); co = company or COMPANY_ID
    if supa_on():
        try:
            rows = _supa("GET", "payroll",
                         "?company_id=eq.%s&name=eq.%s&month=eq.%s&select=*"
                         % (_q(co), _q(name), _q(m)))
            if rows:
                return rows[0]
            rec = {"company_id": co, "name": name, "month": m,
                   "present_days": 0, "advance": 0, "bonus": 0, "last_present": ""}
            _supa("POST", "payroll", "", rec)
            return rec
        except Exception:
            pass
    # резерв: файл/память
    r = PAYROLL.get(name)
    if not r or r.get("month") != m:
        r = {"month": m, "present_days": 0, "advance": 0, "bonus": 0, "last_present": ""}
        PAYROLL[name] = r
    return r

def user_by_name(name):
    for v in all_users():
        if v.get("name") == name:
            return v
    return None

def reload_users():
    """Перечитать пользователей (env + таблица employees) в память."""
    global USERS, USERS_BY_LOGIN
    USERS, USERS_BY_LOGIN = load_users()

_TRANSLIT = {
    "а":"a","б":"b","в":"v","г":"g","д":"d","е":"e","ё":"e","ж":"zh","з":"z",
    "и":"i","й":"y","к":"k","л":"l","м":"m","н":"n","о":"o","п":"p","р":"r",
    "с":"s","т":"t","у":"u","ф":"f","х":"h","ц":"c","ч":"ch","ш":"sh","щ":"sch",
    "ъ":"","ы":"y","ь":"","э":"e","ю":"yu","я":"ya"}

def _slug_login(name):
    """Логин из имени: транслит, латиница/цифры, нижний регистр."""
    s = (name or "").strip().lower()
    out = "".join(_TRANSLIT.get(ch, ch) for ch in s)
    out = _re.sub(r"[^a-z0-9]+", "", out)
    return out or "user"

def _unique_login(base):
    base = base or "user"
    cand = base; i = 1
    while cand.lower() in USERS_BY_LOGIN:
        i += 1; cand = "%s%d" % (base, i)
    return cand

def _emp_row(login, company=None, **f):
    """Полная строка для таблицы employees (берём текущие поля юзера + изменения)."""
    cur = USERS_BY_LOGIN.get(login.lower()) or {}
    secs = f.get("sections", cur.get("sections") or ["myday"])
    if isinstance(secs, (list, tuple)):
        secs = ",".join(secs)
    return {"company_id": (company or cur.get("company") or COMPANY_ID), "login": login,
            "pw": f.get("pw", cur.get("pw", "") or ""),
            "name": f.get("name", cur.get("name", "")),
            "role": f.get("role", cur.get("role", "") or ""),
            "department": f.get("department", cur.get("department", "") or ""),
            "phone": f.get("phone", cur.get("phone", "") or ""),
            "sections": secs or "myday",
            "salary_month": f.get("salary_month", cur.get("salary_month", 0) or 0),
            "daily_rate": f.get("daily_rate", cur.get("daily_rate", 0) or 0),
            "bonus_month": f.get("bonus_month", cur.get("bonus_month", 0) or 0),
            "plan_day": f.get("plan_day", cur.get("plan_day", 0) or 0),
            "video_rate": f.get("video_rate", cur.get("video_rate", 0) or 0),
            "active": f.get("active", True)}

def team_save(row):
    """Записать/обновить сотрудника в Supabase и перечитать в память."""
    _supa("POST", "employees", "?on_conflict=company_id,login", row)
    reload_users()

def _present_in_month(days, m):
    return sum(1 for d, st in (days or {}).items() if isinstance(d, str) and d[:7] == m and st == "p")

SHIFT_HOURS = 10.5                          # часов в смене (цена часа = ставка/день ÷ это)

def rent_commissions(company=None, month=None):
    """Комиссия менеджеров проката: % от выручки (got) аренд, которые ОНИ оформили
    (поле `by`), за месяц. Процент может быть СВОЙ у каждого (d['commissions'][login])
    либо общий по умолчанию (d['commission_pct'], дефолт 10%).
    Возвращает (amount_map, pct_for, default_pct):
      amount_map[by]  — сумма комиссии (ключ = имя/логин, как в поле by),
      pct_for[ключ]   — применённый % (по имени и по логину),
      default_pct     — общий % по умолчанию."""
    co = company or COMPANY_ID
    try:
        d = rent_doc(company)
    except Exception:
        return {}, {}, 10
    default_pct = d.get("commission_pct")
    default_pct = int(float(default_pct)) if (default_pct not in (None, "")) else 10
    per_login = {str(k).lower(): _rnum(v) for k, v in (d.get("commissions") or {}).items()}
    # карты имя→логин и имя/логин→%
    pct_for = {}
    for v in company_users(co):
        lg = (v.get("login") or "").strip().lower()
        nm = (v.get("name") or "").strip()
        pct = per_login.get(lg, default_pct)
        if lg:
            pct_for[lg] = pct
        if nm:
            pct_for[nm] = pct
    m = month or _cur_month()
    got_map = {}
    for r in d.get("rentals", []):
        who = (r.get("by") or "").strip()
        if not who:
            continue
        sd = _rdate(r.get("start"))
        mk = ("%04d-%02d" % (sd.year, sd.month)) if sd else None
        if mk != m:
            continue
        got_map[who] = got_map.get(who, 0) + _rnum(r.get("got"))
    amount_map = {}
    for who, got in got_map.items():
        pct = pct_for.get(who, pct_for.get(who.lower(), default_pct))
        amount_map[who] = int(round(got * pct / 100.0))
    return amount_map, pct_for, default_pct

def _is_video_dept(dep):
    return "мобилограф" in (dep or "").lower()

def rent_fx(company=None):
    """Курс сом за 1$ — для перевода оклада (хранится в сомах) в валюту кабинета проката ($)."""
    try:
        d = rent_doc(company)
        v = d.get("som_per_usd")
        return float(v) if (v not in (None, "") and float(v) > 0) else 87.0
    except Exception:
        return 87.0

def payroll_view(user, rec=None, commission=0, commission_pct=10, fx=0):
    name = user.get("name", "")
    key = _pkey(user)                       # зарплата ведётся по логину (уникален)
    r = rec if rec is not None else payroll_rec(key, user.get("company"))
    days = r.get("days") or {}
    hrs = r.get("hours") or {}
    vids = r.get("videos") or {}
    m = _cur_month(); today = _today_str()
    sal = float(user.get("salary_month") or 0)
    dep = user.get("department", "")
    is_video = _is_video_dept(dep)
    # --- ПРОКАТ (другая компания, не магазин): оклад фиксированный + комиссия с аренд ---
    co_u = user.get("company") or COMPANY_ID
    if co_u != COMPANY_ID:
        # Оклад вводится/хранится в СОМАХ, а кабинет проката ведёт учёт в $ →
        # переводим оклад по курсу. Премия/аванс/комиссия уже в $ (как ввёл владелец).
        _fx = float(fx) if (fx and float(fx) > 0) else 87.0
        accrued = round(sal / _fx)                  # оклад: сом → $
        bonus = float(r.get("bonus") or 0); adv = float(r.get("advance") or 0)
        return {"name": name, "login": user.get("login", ""),
                "role": user.get("role", ""), "department": dep,
                "phone": user.get("phone", "") or "", "sections": user.get("sections", []),
                "salary_month": round(sal / _fx), "salary_som": round(sal), "fx": _fx,
                "daily_rate": float(user.get("daily_rate") or 0),
                "bonus_month": float(user.get("bonus_month") or 0),
                "present_days": _present_in_month(days, m), "partial_days": 0,
                "hours_month": 0, "hours_today": 0, "hours": {}, "hourly_rate": 0, "shift_hours": SHIFT_HOURS,
                "is_video": False, "video_rate": 0, "videos_month": 0, "videos_today": 0,
                "accrued": accrued, "bonus": bonus, "advance": adv,
                "commission": commission, "commission_pct": commission_pct,
                "to_receive": round(accrued + bonus + commission - adv), "days": days,
                "marked_today": days.get(today) == "p", "marked_absent_today": days.get(today) == "a"}
    # --- МОБИЛОГРАФЫ: зарплата по числу отснятых видео ---
    if is_video:
        vrate = float(user.get("video_rate") or 0)
        if vrate <= 0 and sal > 0:
            vrate = round(sal / 30.0)       # по умолчанию 30 видео = полный оклад
        videos_month = sum(int(c or 0) for d, c in vids.items() if isinstance(d, str) and d[:7] == m)
        accrued = round(videos_month * vrate)
        bonus = float(r.get("bonus") or 0); adv = float(r.get("advance") or 0)
        return {"name": name, "login": user.get("login", ""),
                "role": user.get("role", ""), "department": dep,
                "phone": user.get("phone", "") or "",
                "sections": user.get("sections", []),
                "salary_month": sal, "bonus_month": float(user.get("bonus_month") or 0),
                "is_video": True, "video_rate": round(vrate),
                "videos_month": videos_month, "videos_today": int(vids.get(today) or 0),
                "videos": vids,
                "present_days": 0, "partial_days": 0, "hours_month": 0, "hours_today": 0, "hours": {},
                "accrued": accrued, "bonus": bonus, "advance": adv,
                "commission": commission, "commission_pct": commission_pct,
                "to_receive": round(accrued + bonus + commission - adv), "days": days,
                "marked_today": False, "marked_absent_today": False}
    rate = float(user.get("daily_rate") or 0)
    if rate <= 0 and sal > 0:
        rate = round(sal / 30.0)            # оклад ÷ 30 (магазин работает каждый день)
    hr_precise = (rate / SHIFT_HOURS) if rate > 0 else 0.0
    hourly_rate = round(hr_precise)         # цена часа (для показа)
    # За месяц: «пришёл» (полный день), частичные дни (по часам — пришёл не весь день) и «не пришёл» (пропуск).
    present_days = 0; partial_days = 0; hours_month = 0.0; absent_days = 0
    partial_deduct = 0.0                    # недоработка в частичные дни (пришёл, но меньше смены)
    seen = set()
    for d, hv in hrs.items():
        if not (isinstance(d, str) and d[:7] == m):
            continue
        h = float(hv or 0)
        if h > 0:
            partial_days += 1; hours_month += h; seen.add(d)
            partial_deduct += max(0.0, (SHIFT_HOURS - min(h, SHIFT_HOURS)) / SHIFT_HOURS) * rate
    for d, st in days.items():
        if not (isinstance(d, str) and d[:7] == m) or d in seen:
            continue
        if st == "p":
            present_days += 1
        elif st == "a":
            absent_days += 1
    hours_month = round(hours_month, 1)
    # ЗАРПЛАТА = ПОЛНЫЙ ОКЛАД − пропуски сверх нормы выходных − недоработка в частичные дни.
    # Каждому положено `weekends` выходных/мес (по умолч. 4): первые N пропусков НЕ вычитаются.
    # С (N+1)-го пропуска — минус дневная ставка за каждый лишний день. Неотмеченные дни ОПЛАЧИВАЮТСЯ.
    weekends = int(float(user.get("weekend_days"))) if user.get("weekend_days") not in (None, "") else 4
    free_used = min(absent_days, weekends)           # использованные выходные (не вычитаются)
    deduct_days = max(0, absent_days - weekends)      # пропуски сверх нормы — вычитаются по ставке
    accrued = round(max(0.0, sal - deduct_days * rate - partial_deduct))
    bonus = float(r.get("bonus") or 0); adv = float(r.get("advance") or 0)
    return {"name": name, "login": user.get("login", ""),
            "role": user.get("role", ""), "department": user.get("department", ""),
            "phone": user.get("phone", "") or "",
            "sections": user.get("sections", []),
            "salary_month": sal, "daily_rate": rate, "bonus_month": float(user.get("bonus_month") or 0),
            "present_days": present_days, "partial_days": partial_days,
            "absent_days": absent_days, "deduct_days": deduct_days,
            "paid_weekends": free_used, "weekend_days": weekends,
            "accrued": accrued, "bonus": bonus,
            "hourly_rate": hourly_rate, "shift_hours": SHIFT_HOURS,
            "hours_month": hours_month, "hours_today": float(hrs.get(today) or 0),
            "hours": hrs,
            "is_video": False, "video_rate": 0, "videos_month": 0, "videos_today": 0,
            "commission": commission, "commission_pct": commission_pct,
            "advance": adv, "to_receive": round(accrued + bonus + commission - adv), "days": days,
            "marked_today": days.get(today) == "p", "marked_absent_today": days.get(today) == "a"}

def payroll_all(company=None, month=None):
    co = company or COMPANY_ID
    m = month or _cur_month()
    # ВСЕ записи зарплаты за месяц — ОДНИМ запросом (а не по запросу на каждого: было N+1, ~13с)
    recs = None
    if supa_on():
        recs = {}
        try:
            rows = _supa("GET", "payroll",
                         "?company_id=eq.%s&month=eq.%s&select=*" % (_q(co), _q(m)))
            for row in (rows or []):
                recs[row.get("name")] = row
        except Exception:
            recs = None                     # не вышло — откат на поштучный режим
    comm_map, pct_for, default_pct = rent_commissions(co)   # комиссия проката за месяц (по полю `by`)
    _fx_co = rent_fx(co)                                     # курс сом→$ для оклада (один на компанию)
    def _comm(v):
        return comm_map.get((v.get("name") or "").strip(), 0) or comm_map.get((v.get("login") or "").strip(), 0)
    def _cpct(v):
        return pct_for.get((v.get("name") or "").strip(), pct_for.get((v.get("login") or "").strip(), default_pct))
    seen = set(); out = []
    for v in company_users(co):
        if "all" in v.get("sections", []) or v.get("owner"):  # владельца не показываем
            continue
        key = _pkey(v)
        if not key or key in seen:
            continue
        seen.add(key)
        if recs is not None:
            out.append(payroll_view(v, recs.get(key) or {}, _comm(v), _cpct(v), _fx_co))   # без обращения к базе
        else:
            out.append(payroll_view(v, None, _comm(v), _cpct(v), _fx_co))
    return out

# --- Планы по отделам (продажи/день) ---
DEPTPLAN = {}                # резерв в памяти/файле
DEFAULT_DEPT_PLAN = 250000   # план по умолчанию на отдел в день

def _dept_list(company=None):
    out = []
    for v in company_users(company):
        if "all" in v.get("sections", []) or v.get("owner"):
            continue
        d = (v.get("department") or "").strip()
        if d and d not in out:
            out.append(d)
    return out

def _dept_count(dep, company=None):
    return sum(1 for v in company_users(company)
               if (v.get("department") or "").strip() == dep
               and "all" not in v.get("sections", []) and not v.get("owner"))

def dept_plan_rec(dep, company=None):
    co = company or COMPANY_ID
    if supa_on():
        try:
            rows = _supa("GET", "dept_plan",
                         "?company_id=eq.%s&department=eq.%s&select=*" % (_q(co), _q(dep)))
            if rows:
                return rows[0]
            rec = {"company_id": co, "department": dep,
                   "plan_day": DEFAULT_DEPT_PLAN, "facts": {}}
            _supa("POST", "dept_plan", "", rec)
            return rec
        except Exception:
            pass
    r = DEPTPLAN.get(dep)
    if not r:
        r = {"department": dep, "plan_day": DEFAULT_DEPT_PLAN, "facts": {}}
        DEPTPLAN[dep] = r
    return r

def dept_plan_upsert(rec):
    if supa_on():
        try:
            r = dict(rec); r.setdefault("company_id", COMPANY_ID); r.pop("updated_at", None)
            _supa("POST", "dept_plan", "?on_conflict=company_id,department", r)
            return
        except Exception:
            pass
    DEPTPLAN[rec.get("department")] = rec

def dept_plan_all(company=None):
    co = company or COMPANY_ID
    today = _today_str(); out = []
    recs = None
    if supa_on():
        recs = {}
        try:
            rows = _supa("GET", "dept_plan", "?company_id=eq.%s&select=*" % _q(co))
            for row in (rows or []):
                recs[row.get("department")] = row
        except Exception:
            recs = None
    for dep in _dept_list(co):
        if dep == "Администраторы" or _is_video_dept(dep):   # админы и мобилографы не продают — плана нет
            continue
        if recs is not None:
            r = recs.get(dep) or {"plan_day": DEFAULT_DEPT_PLAN, "facts": {}}
        else:
            r = dept_plan_rec(dep, co)
        plan = float(r.get("plan_day") or 0)
        facts = r.get("facts") or {}
        fact = float(facts.get(today) or 0)
        pct = round(fact / plan * 100) if plan > 0 else 0
        out.append({"department": dep, "plan_day": plan, "fact": fact,
                    "pct": pct, "staff": _dept_count(dep, co)})
    return out


# ====== ПОСТАВЩИКИ (долги) и РАСХОДЫ ======
def _days_ago(n):
    t = time.localtime(time.time() - n * 86400)
    return "%04d-%02d-%02d" % (t.tm_year, t.tm_mon, t.tm_mday)

def suppliers_list(company=None):
    """Поставщики с подсчётом текущего долга: долг = (взял в долг) − (отдал деньги)."""
    co = company or COMPANY_ID
    sups, txns = [], []
    if supa_on():
        # две таблицы читаем одновременно, а не по очереди (каждая — свой поход в базу)
        (s_rows, s_err), (t_rows, t_err) = _par(
            lambda: _supa_all("suppliers", "?company_id=eq.%s&select=*&order=name,id" % _q(co)),
            lambda: _supa_all("supplier_txns",
                              "?company_id=eq.%s&select=*&order=date.desc,id.desc" % _q(co)))
        if s_err is None:
            sups = s_rows or []
            if t_err is None:
                txns = t_rows or []
    bs = {}
    for t in txns:
        bs.setdefault(t.get("supplier_id"), []).append(t)
    out = []
    for s in sups:
        ts = bs.get(s.get("id"), [])
        taken = sum(_num(t.get("amount")) for t in ts if t.get("type") == "debt")
        paid = sum(_num(t.get("amount")) for t in ts if t.get("type") == "payment")
        out.append({"id": s.get("id"), "name": s.get("name", ""), "note": s.get("note", ""),
                    "debt": round(taken - paid), "total_taken": round(taken),
                    "total_paid": round(paid), "txns": ts})   # вся история (раньше 60 последних)
    return {"suppliers": out, "total_debt": round(sum(s["debt"] for s in out)), "count": len(out)}

def sales_sums(rows=None):
    """Выручка и прибыль по периодам (день/неделя/месяц): сохранённые дни + сегодня живьём.
    rows — уже прочитанные строки sales_daily (date, sales, profit), чтобы не читать её дважды."""
    today = _today_str()
    days = {}
    if supa_on():
        try:
            if rows is None:
                rows = _supa_all("sales_daily",
                                 "?company_id=eq.%s&select=date,sales,profit&order=date" % _q(COMPANY_ID))
            for r in rows:
                days[r.get("date")] = {"sales": _num(r.get("sales")), "profit": _num(r.get("profit"))}
        except Exception:
            pass
    try:
        s = cached("sales", 30, build_sales)
        if not s.get("stale"):
            days[today] = {"sales": _num(s.get("net_sales")), "profit": _num(s.get("profit"))}
    except Exception:
        pass
    wk, mo = _days_ago(6), today[:7]
    def agg(pred):
        return (sum(v["sales"] for d, v in days.items() if pred(d)),
                sum(v["profit"] for d, v in days.items() if pred(d)))
    res = {}
    for key, pred in (("today", lambda d: d == today),
                      ("week", lambda d: d >= wk),
                      ("month", lambda d: (d or "")[:7] == mo)):
        sa, pr = agg(pred)
        res[key] = {"sales": round(sa), "profit": round(pr)}
    return res

def expenses_view(company=None):
    """Расходы: список, суммы по периодам, по категориям и ЧИСТАЯ ПРИБЫЛЬ = прибыль − расходы.
    Для НЕ-Бизмарт компаний прибыль/выручка (1С) пока не считаем — только расходы (0, пока
    не появятся первые данные о продажах WB)."""
    co = company or COMPANY_ID
    rows = []
    sd = None      # строки sales_daily (дата, выручка, прибыль) — одно чтение и для сумм, и помесячно
    if supa_on():
        # расходы и дневные продажи читаем одновременно (раньше — три похода в базу подряд,
        # причём sales_daily дважды одним и тем же запросом)
        jobs = [lambda: _supa_all("expenses",
                                  "?company_id=eq.%s&select=*&order=date.desc,id.desc" % _q(co))]
        if co == BIZMART_ID:
            jobs.append(lambda: _supa_all("sales_daily",
                                          "?company_id=eq.%s&select=date,sales,profit&order=date.asc" % _q(co)))
        got = _par(*jobs)
        rows = (got[0][0] or []) if got[0][1] is None else []
        if len(got) > 1 and got[1][1] is None:
            sd = got[1][0] or []
    today = _today_str(); wk = _days_ago(6); mo = today[:7]
    def esum(pred):
        return round(sum(_num(r.get("amount")) for r in rows if pred(r.get("date", ""))))
    e = {"today": esum(lambda d: d == today),
         "week": esum(lambda d: d >= wk),
         "month": esum(lambda d: (d or "")[:7] == mo)}
    if co != BIZMART_ID and co not in GG_CATALOG_COMPANIES:
        # реальные удержания WB (комиссия/логистика/хранение/штрафы) — тоже расходы,
        # прибавляем к тому, что владелец внёс вручную, чтобы «Расходы» вверху были полными
        pass   # внешних удержаний нет: Wildberries отключён
    cat = {}
    for r in rows:
        if (r.get("date", "") or "")[:7] == mo:
            c = (r.get("category") or "Без категории")
            cat[c] = cat.get(c, 0) + _num(r.get("amount"))
    by_cat = [{"category": k, "amount": round(v)} for k, v in sorted(cat.items(), key=lambda i: -i[1])]
    _empty = {p: {"sales": 0, "profit": 0} for p in ("today", "week", "month")}
    ss = (sales_sums(sd if co == COMPANY_ID else None) if co == BIZMART_ID
          else (gg_sales_sums(co) if co in GG_CATALOG_COMPANIES else _empty))
    periods = {}
    for p in ("today", "week", "month"):
        periods[p] = {"sales": ss[p]["sales"], "profit": ss[p]["profit"],
                      "expense": e[p], "net": round(ss[p]["profit"] - e[p])}
    # ПО МЕСЯЦАМ — для анализа сезонности (выручка/прибыль/расходы/чистая по каждому месяцу).
    mrev = {}
    sales_by_day = []   # дневные продажи — чтобы фронт мог посчитать выручку/прибыль за ЛЮБОЙ период
    if supa_on() and co == BIZMART_ID and sd is not None:
        try:
            for r in (sd or []):
                dd = r.get("date") or ""
                if dd:
                    sales_by_day.append({"date": dd, "sales": round(_num(r.get("sales"))),
                                         "profit": round(_num(r.get("profit")))})
                mm = dd[:7]
                if not mm:
                    continue
                m = mrev.setdefault(mm, {"sales": 0.0, "profit": 0.0})
                m["sales"] += _num(r.get("sales")); m["profit"] += _num(r.get("profit"))
        except Exception:
            pass
    mexp = {}
    for r in rows:
        mm = (r.get("date", "") or "")[:7]
        if mm:
            mexp[mm] = mexp.get(mm, 0.0) + _num(r.get("amount"))
    by_month = []
    for mm in sorted(set(list(mrev.keys()) + list(mexp.keys()))):
        sv = mrev.get(mm, {"sales": 0.0, "profit": 0.0}); ev = mexp.get(mm, 0.0)
        by_month.append({"month": mm, "sales": round(sv["sales"]), "profit": round(sv["profit"]),
                         "expense": round(ev), "net": round(sv["profit"] - ev)})
    # Список отдаём шире (было 200 — из-за этого фронт недосчитывал «Расходы за месяц»,
    # когда строк за месяц больше 200). Итоговые суммы всё равно берём из periods (по ВСЕМ строкам).
    res = {"expenses": rows, "by_category": by_cat, "periods": periods,
           "by_month": by_month, "sales_by_day": sales_by_day, "total_count": len(rows)}
    return res

# ================== GUZI GOLD: самостоятельный склад ювелирки (без 1С/WB) ==================
def _gg_next_sku(co):
    """Монотонный артикул на компанию: GG-P001, GG-P002... (тот же приём, что _rent_newid)."""
    key = "gg_seq_" + co
    seq = int(kv_load(key) or 0) + 1
    kv_save(key, seq)
    return "GG-P%03d" % seq

def gg_prices(co):
    return kv_load("gg_prices_" + co) or {"gold_per_g": 0, "silver_per_g": 0, "updated_at": 0}

def gg_set_prices(co, gold, silver):
    v = {"gold_per_g": _num(gold), "silver_per_g": _num(silver), "updated_at": int(time.time())}
    kv_save("gg_prices_" + co, v)
    return v

def _gg_sale_price(prod, prices):
    per_g = prices.get("gold_per_g") if prod.get("material") == "золото" else prices.get("silver_per_g")
    return round(_num(prod.get("weight_g")) * _num(per_g))

def gg_products_list(co, q=""):
    if not supa_on():
        return {"items": [], "count": 0, "prices": gg_prices(co)}
    try:
        rows = _supa("GET", "gg_products",
                     "?company_id=eq.%s&active=eq.true&select=*&order=created_at.desc" % _q(co))
    except Exception:
        rows = []
    ql = (q or "").strip().lower()
    if ql:
        rows = [r for r in rows if ql in (r.get("name", "") or "").lower()
                or ql in (r.get("sku", "") or "").lower()]
    prices = gg_prices(co)
    out = []
    for r in rows:
        r = dict(r)
        r["suggest_price"] = _gg_sale_price(r, prices)
        out.append(r)
    return {"items": out, "count": len(out), "prices": prices}

def gg_analytics(co):
    if not supa_on():
        return {"by_category": [], "sold_by_category": []}
    try:
        prod = _supa("GET", "gg_products", "?company_id=eq.%s&active=eq.true&select=*" % _q(co))
    except Exception:
        prod = []
    try:
        sales = _supa("GET", "gg_sales", "?company_id=eq.%s&select=*" % _q(co))
    except Exception:
        sales = []
    cats = {}
    for p in prod:
        c = p.get("category") or "—"
        d = cats.setdefault(c, {"category": c, "items": 0, "qty": 0, "cost": 0.0})
        d["items"] += 1
        d["qty"] += int(p.get("qty") or 0)
        d["cost"] += _num(p.get("purchase_price")) * int(p.get("qty") or 0)
    sold = {}
    for s in sales:
        c = s.get("category") or "—"
        d = sold.setdefault(c, {"category": c, "qty_sold": 0, "revenue": 0.0, "profit": 0.0})
        qty = int(s.get("qty") or 0)
        d["qty_sold"] += qty
        d["revenue"] += _num(s.get("sale_price")) * qty
        d["profit"] += (_num(s.get("sale_price")) - _num(s.get("cost_price"))) * qty
    for v in cats.values():
        v["cost"] = round(v["cost"])
    for v in sold.values():
        v["revenue"] = round(v["revenue"]); v["profit"] = round(v["profit"])
    return {"by_category": sorted(cats.values(), key=lambda x: x["category"]),
            "sold_by_category": sorted(sold.values(), key=lambda x: x["category"])}

def gg_sales_sums(co):
    """Выручка/прибыль по периодам — для «Финансы» (тот же формат, что sales_sums)."""
    today = _today_str(); wk = _days_ago(6); mo = today[:7]
    rows = []
    if supa_on():
        try:
            rows = _supa("GET", "gg_sales", "?company_id=eq.%s&select=*" % _q(co))
        except Exception:
            rows = []
    def agg(pred):
        sa = pr = 0.0
        for r in rows:
            if not pred(r.get("date", "")):
                continue
            qty = int(r.get("qty") or 0)
            sa += _num(r.get("sale_price")) * qty
            pr += (_num(r.get("sale_price")) - _num(r.get("cost_price"))) * qty
        return round(sa), round(pr)
    res = {}
    for key, pred in (("today", lambda d: d == today), ("week", lambda d: d >= wk),
                      ("month", lambda d: (d or "")[:7] == mo)):
        sa, pr = agg(pred)
        res[key] = {"sales": sa, "profit": pr}
    return res

def gg_sales_report(co, period=None):
    if not supa_on():
        return {"sales": [], "count": 0}
    try:
        rows = _supa("GET", "gg_sales",
                     "?company_id=eq.%s&select=*&order=date.desc,id.desc&limit=2000" % _q(co))
    except Exception:
        rows = []
    if period:
        rows = [r for r in rows if (r.get("date", "") or "").startswith(period)]
    return {"sales": rows, "count": len(rows)}


# ====== РЫНОК: цены товаров на маркетплейсах (Wildberries) ======
def rub_to_kgs():
    """Курс рубль→сом (для перевода цен WB). Кэш 6 часов, запасной ~1.2."""
    def fetch():
        try:
            req = urllib.request.Request("https://open.er-api.com/v6/latest/RUB",
                                         headers={"User-Agent": "Shturval/1.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.loads(r.read().decode("utf-8"))
            v = float(d.get("rates", {}).get("KGS") or 0)
            return v if v > 0 else 1.2
        except Exception:
            return 1.2
    return cached("rub_kgs", 21600, fetch)

def market_search(q):
    """Поиск цен товара на Wildberries (открытый поиск, без ключей). Цены WB в рублях
    переводим в сом. Результат кэшируем на 5 мин на запрос (бережём лимит WB)."""
    q = (q or "").strip()
    if not q:
        return {"items": [], "query": "", "source": "Wildberries"}
    def fetch():
        url = ("https://search.wb.ru/exactmatch/ru/common/v5/search"
               "?appType=1&curr=rub&dest=-1257786&resultset=catalog&sort=popular&spp=30&query="
               + _q(q))
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Shturval/1.0",
            "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    try:
        data = cached("mkt:" + q.lower(), 300, fetch)
    except urllib.error.HTTPError as e:
        return {"items": [], "query": q, "source": "Wildberries",
                "error": "WB ответил HTTP %s — попробуй чуть позже" % e.code}
    except Exception as e:
        return {"items": [], "query": q, "source": "Wildberries", "error": str(e)}
    products = (data or {}).get("products", []) or []
    rate = rub_to_kgs()
    items = []
    for x in products[:40]:
        sizes = x.get("sizes", []) or []
        pr = 0
        if sizes:
            pr = (sizes[0].get("price") or {}).get("product") or (sizes[0].get("price") or {}).get("basic") or 0
        rub = (pr or 0) / 100.0
        items.append({"id": x.get("id"), "name": x.get("name", ""), "brand": x.get("brand", ""),
                      "price_rub": round(rub), "price_kgs": round(rub * rate),
                      "rating": x.get("reviewRating") or x.get("rating"),
                      "feedbacks": x.get("feedbacks") or 0,
                      "supplier": x.get("supplier", ""),
                      "link": "https://www.wildberries.ru/catalog/%s/detail.aspx" % x.get("id")})
    # дешёвые/дорогие для ориентира
    prices = [i["price_kgs"] for i in items if i["price_kgs"] > 0]
    return {"items": items, "query": q, "source": "Wildberries", "rate": round(rate, 3),
            "count": len(items),
            "min_kgs": min(prices) if prices else 0, "max_kgs": max(prices) if prices else 0,
            "avg_kgs": round(sum(prices) / len(prices)) if prices else 0}


# ====== РЕКЛАМА (Meta Marketing API — таргет прямо из «Штурвала») ======
ADS_GRAPH = "https://graph.facebook.com/v21.0"
ADS_CUR_MULT = 100   # Meta принимает бюджет в «копейках» (minor units). Для сома/тенге/рубля = 100.

# Цель «по-человечески» → настройки кампании/оптимизации Meta (новый формат ODAX).
# opts — допустимые цели оптимизации группы (первая = по умолчанию). dest=True → выбор Direct/WA/Messenger.
ADS_OBJECTIVES = {
    "awareness":  {"objective": "OUTCOME_AWARENESS", "label": "Узнаваемость / охват", "cta": "LEARN_MORE",
                   "opts": ["REACH", "IMPRESSIONS", "THRUPLAY"]},
    "traffic":    {"objective": "OUTCOME_TRAFFIC", "label": "Трафик / переходы", "cta": "LEARN_MORE",
                   "opts": ["LINK_CLICKS", "LANDING_PAGE_VIEWS", "REACH", "IMPRESSIONS"]},
    "engagement": {"objective": "OUTCOME_ENGAGEMENT", "label": "Вовлечённость", "cta": "LEARN_MORE",
                   "opts": ["POST_ENGAGEMENT", "REACH", "IMPRESSIONS", "THRUPLAY"]},
    "messages":   {"objective": "OUTCOME_ENGAGEMENT", "label": "Сообщения", "cta": "MESSAGE_PAGE", "dest": True,
                   "opts": ["CONVERSATIONS", "LINK_CLICKS"]},
    "leads":      {"objective": "OUTCOME_LEADS", "label": "Лиды / заявки", "cta": "SIGN_UP",
                   "opts": ["CONVERSATIONS", "LINK_CLICKS", "LEAD_GENERATION"]},
    "sales":      {"objective": "OUTCOME_SALES", "label": "Продажи", "cta": "SHOP_NOW",
                   "opts": ["LINK_CLICKS", "CONVERSATIONS", "OFFSITE_CONVERSIONS"]},
}
OPT_LABELS = {"REACH": "Охват", "IMPRESSIONS": "Показы", "LINK_CLICKS": "Клики по ссылке",
    "LANDING_PAGE_VIEWS": "Просмотры страницы", "POST_ENGAGEMENT": "Вовлечённость",
    "THRUPLAY": "Просмотры видео", "CONVERSATIONS": "Переписки", "LEAD_GENERATION": "Заявки (форма)",
    "OFFSITE_CONVERSIONS": "Конверсии (нужен пиксель)"}
CTA_TYPES = [("LEARN_MORE", "Подробнее"), ("SHOP_NOW", "В магазин"), ("ORDER_NOW", "Заказать"),
    ("SIGN_UP", "Регистрация"), ("MESSAGE_PAGE", "Написать"), ("WHATSAPP_MESSAGE", "Написать в WhatsApp"),
    ("CONTACT_US", "Связаться"), ("SUBSCRIBE", "Подписаться"), ("GET_OFFER", "Получить предложение"),
    ("BOOK_TRAVEL", "Забронировать"), ("CALL_NOW", "Позвонить"), ("DOWNLOAD", "Скачать"),
    ("NO_BUTTON", "Без кнопки")]
BID_STRATEGIES = [("LOWEST_COST_WITHOUT_CAP", "Минимальная цена (авто, рекомендуется)"),
    ("LOWEST_COST_WITH_BID_CAP", "С предельной ставкой"), ("COST_CAP", "Контроль цены за результат")]
# Плейсменты: где показывать (ручной режим). key → (платформа, позиция, подпись)
PLACEMENTS = [
    ("ig_stream", "instagram", "stream", "Instagram — лента"),
    ("ig_story", "instagram", "story", "Instagram — сторис"),
    ("ig_reels", "instagram", "reels", "Instagram — Reels"),
    ("ig_explore", "instagram", "explore", "Instagram — интересное"),
    ("fb_feed", "facebook", "feed", "Facebook — лента"),
    ("fb_story", "facebook", "story", "Facebook — сторис"),
    ("fb_reels", "facebook", "facebook_reels", "Facebook — Reels"),
    ("fb_marketplace", "facebook", "marketplace", "Facebook — Маркетплейс"),
    ("fb_video", "facebook", "video_feeds", "Facebook — видеолента"),
]

def _ads_cfg(company=None):
    cc = company_cfg(company)
    return {"token": cc["meta_ads_token"], "act": cc["meta_ad_account"],
            "page": cc["meta_page_id"],
            "ig": cc["meta_ig_id"] or CFG.get("IG_ACCOUNT_ID", "")}

def ads_on():
    c = _ads_cfg(); return bool(c["token"] and c["act"])

def _act(c=None):
    c = c or _ads_cfg(); a = (c["act"] or "").strip()
    return a if a.startswith("act_") else ("act_" + a if a else "")

def _ads_req(method, path, params=None, timeout=45):
    """Запрос к Meta Graph API. GET — параметры в URL, POST — в теле. Ошибки Meta
    разворачиваем в понятное сообщение (error_user_msg)."""
    c = _ads_cfg()
    if not c["token"]:
        raise RuntimeError("Не задан токен Meta (META_ADS_TOKEN) — добавьте его в настройки сервера.")
    url = ADS_GRAPH + "/" + str(path).lstrip("/")
    p = dict(params or {}); p["access_token"] = c["token"]
    if method == "GET":
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(p),
                                     headers={"User-Agent": "Shturval/1.0"})
    else:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(p).encode("utf-8"),
                                     headers={"User-Agent": "Shturval/1.0"})
        req.get_method = lambda: method
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            eo = (json.loads(e.read().decode()) or {}).get("error") or {}
            msg = eo.get("error_user_msg") or eo.get("message") or str(e)
        except Exception:
            msg = str(e)
        raise RuntimeError("Meta: " + msg)

def _ads_iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(int(ts)))

def ads_status():
    """Готовность рекламы: доступы + данные аккаунта + СПРАВОЧНИКИ для мастера (цели,
    оптимизации, CTA, ставки, плейсменты) — чтобы фронт отрисовал полный Ads Manager."""
    c = _ads_cfg()
    st = {"configured": ads_on(), "has_token": bool(c["token"]), "has_account": bool(c["act"]),
          "has_page": bool(c["page"]), "has_ig": bool(c["ig"]),
          "objectives": [{"key": k, "label": v["label"], "dest": bool(v.get("dest")),
                          "opts": [{"key": o, "label": OPT_LABELS.get(o, o)} for o in v["opts"]]}
                         for k, v in ADS_OBJECTIVES.items()],
          "cta_types": [{"key": k, "label": l} for k, l in CTA_TYPES],
          "bid_strategies": [{"key": k, "label": l} for k, l in BID_STRATEGIES],
          "placements": [{"key": k, "label": lbl} for k, _pf, _pos, lbl in PLACEMENTS]}
    if not ads_on():
        return st
    try:
        acc = _ads_req("GET", _act(c), {"fields": "name,currency,account_status,amount_spent"})
        st["account_name"] = acc.get("name"); st["currency"] = acc.get("currency")
        st["account_status"] = acc.get("account_status")   # 1 = активен
        st["spent"] = round(_num(acc.get("amount_spent", 0)) / ADS_CUR_MULT)
    except Exception as e:
        st["error"] = str(e)
    return st

_ig_id_cache = {"id": None}
def ads_ig_id():
    """ID инстаграм-аккаунта для рекламы: из конфига, иначе вычисляем по Странице."""
    c = _ads_cfg()
    if c["ig"]:
        return c["ig"]
    if _ig_id_cache["id"]:
        return _ig_id_cache["id"]
    if c["page"]:
        try:
            d = _ads_req("GET", str(c["page"]), {"fields": "instagram_business_account"})
            iid = (d.get("instagram_business_account") or {}).get("id")
            if iid:
                _ig_id_cache["id"] = iid
                return iid
        except Exception:
            pass
    return ""

def ads_list_posts(limit=30):
    """Список постов инстаграма (для продвижения готового поста). Возвращает превью."""
    if not ads_on():
        return {"posts": [], "configured": False}
    iid = ads_ig_id()
    if not iid:
        return {"posts": [], "error": "Не найден инстаграм-аккаунт. Привяжите Instagram к Странице/кабинету."}
    try:
        d = _ads_req("GET", str(iid) + "/media",
                     {"fields": "id,caption,media_type,media_url,thumbnail_url,permalink,timestamp,like_count,comments_count",
                      "limit": int(limit)})
    except Exception as e:
        return {"posts": [], "error": str(e)}
    posts = []
    for m in (d.get("data") or []):
        posts.append({"id": m.get("id"),
                      "caption": (m.get("caption") or "")[:140],
                      "type": m.get("media_type"),
                      "thumb": m.get("thumbnail_url") or m.get("media_url"),
                      "permalink": m.get("permalink"),
                      "likes": int(_num(m.get("like_count"))),
                      "comments": int(_num(m.get("comments_count"))),
                      "time": m.get("timestamp")})
    return {"posts": posts, "configured": True}

def ads_search_interests(q):
    if not (q and ads_on()):
        return {"items": []}
    d = _ads_req("GET", "search", {"type": "adinterest", "q": q, "limit": 25})
    return {"items": [{"id": x.get("id"), "name": x.get("name"),
                       "audience": x.get("audience_size_upper_bound") or x.get("audience_size")}
                      for x in (d.get("data") or [])]}

def ads_suggest_interests(names):
    """Умные рекомендации интересов: по уже выбранным Meta предлагает похожие
    (как «прощупывание аудитории» в Ads Manager). names — список названий интересов."""
    names = [n for n in (names or []) if n]
    if not (names and ads_on()):
        return {"items": []}
    d = _ads_req("GET", "search", {"type": "adinterestsuggestion",
                 "interest_list": json.dumps(names), "limit": 30})
    return {"items": [{"id": x.get("id"), "name": x.get("name"),
                       "audience": x.get("audience_size_upper_bound") or x.get("audience_size")}
                      for x in (d.get("data") or [])]}

def ads_search_geo(q):
    if not (q and ads_on()):
        return {"items": []}
    d = _ads_req("GET", "search", {"type": "adgeolocation",
                 "location_types": '["city","region","country"]', "q": q, "limit": 20})
    out = []
    for x in (d.get("data") or []):
        out.append({"key": x.get("key"), "name": x.get("name"), "type": x.get("type"),
                    "region": x.get("region"), "country": x.get("country_name")})
    return {"items": out}

def ads_search_locales(q):
    """Поиск языков (locale) для таргетинга по языку аудитории."""
    if not (q and ads_on()):
        return {"items": []}
    d = _ads_req("GET", "search", {"type": "adlocale", "q": q, "limit": 20})
    return {"items": [{"key": x.get("key"), "name": x.get("name")} for x in (d.get("data") or [])]}

def ads_search_behaviors(q):
    """Поиск поведенческих характеристик аудитории."""
    if not (q and ads_on()):
        return {"items": []}
    d = _ads_req("GET", "search", {"type": "adTargetingCategory", "class": "behaviors", "q": q, "limit": 20})
    return {"items": [{"id": x.get("id"), "name": x.get("name"),
                       "audience": x.get("audience_size_upper_bound") or x.get("audience_size")}
                      for x in (d.get("data") or [])]}

def ads_campaigns():
    if not ads_on():
        return {"campaigns": [], "configured": False}
    # Четыре независимых чтения Meta — одновременно, а не по очереди (было ~5 с, это плитка
    # «Реклама» на «Главной» и список кампаний). Ошибка списка кампаний — как раньше, наружу;
    # ошибки остальных трёх — как раньше, молча (их данные просто пустые).
    act = _act()
    (d, d_err), (di, di_err), (dt, dt_err), (asd, asd_err) = _par(
        lambda: _ads_req("GET", act + "/campaigns",
                         {"fields": "name,status,effective_status,objective,daily_budget,created_time", "limit": 50}),
        lambda: _ads_req("GET", act + "/insights",
                         {"level": "campaign", "fields": "campaign_id,spend,reach,impressions,clicks,actions",
                          "date_preset": "maximum", "limit": 200}),
        # Расход за СЕГОДНЯ по кампаниям — реальный признак «крутится сейчас»
        # (поле status у кампании остаётся ACTIVE, даже когда группы объявлений на паузе).
        lambda: _ads_req("GET", act + "/insights",
                         {"level": "campaign", "fields": "campaign_id,spend",
                          "date_preset": "today", "limit": 200}),
        # Активно откручивающиеся группы объявлений: даёт (а) какие кампании реально
        # доставляются и (б) бюджет с уровня групп, если на кампании он нулевой (CBO выкл.).
        lambda: _ads_req("GET", act + "/adsets",
                         {"fields": "campaign_id,daily_budget,effective_status",
                          "filtering": json.dumps([{"field": "effective_status", "operator": "IN",
                                                    "value": ["ACTIVE"]}]),
                          "limit": 200}))
    if d_err is not None:
        raise d_err
    ins = {}
    try:
        if di_err is not None:
            raise di_err
        for r in (di.get("data") or []):
            ins[r.get("campaign_id")] = r
    except Exception:
        pass
    today = {}
    try:
        if dt_err is not None:
            raise dt_err
        for r in (dt.get("data") or []):
            today[r.get("campaign_id")] = _num(r.get("spend", 0))
    except Exception:
        pass
    live_camps = set()
    adset_budget = {}
    try:
        if asd_err is not None:
            raise asd_err
        for a in (asd.get("data") or []):
            cid = a.get("campaign_id")
            if cid:
                live_camps.add(cid)
                adset_budget[cid] = adset_budget.get(cid, 0) + _num(a.get("daily_budget", 0))
    except Exception:
        pass
    def _action(i, *types):
        """Сумма по нужным типам действий (напр. начатые переписки)."""
        tot = 0
        for a in (i.get("actions") or []):
            if a.get("action_type") in types:
                tot += int(_num(a.get("value")))
        return tot
    out = []
    for c in (d.get("data") or []):
        cid = c.get("id")
        i = ins.get(cid, {})
        eff = c.get("effective_status") or c.get("status")
        sp_today = today.get(cid, 0)
        cbudget = _num(c.get("daily_budget", 0))
        budget = cbudget if cbudget > 0 else adset_budget.get(cid, 0)
        # Три честных состояния, а не один «активна»:
        #  spending   — реально тратит деньги СЕГОДНЯ (это и есть «крутится»);
        #  armed      — включена и есть активная группа, но пока $0 за сегодня (готова/раскачивается);
        #  eff ACTIVE без активных групп — тумблер включён, но группы на паузе (деньги не идут).
        spending = sp_today > 0
        armed = (eff == "ACTIVE") and (cid in live_camps)
        delivering = spending or armed   # совместимость: «работает вообще»
        out.append({"id": cid, "name": c.get("name"), "status": c.get("status"),
                    "effective_status": eff, "delivering": delivering,
                    "spending": spending, "armed": armed,
                    "objective": c.get("objective"),
                    "budget": round(budget / ADS_CUR_MULT),
                    "spend_today": round(sp_today, 2),
                    "spend": round(_num(i.get("spend", 0))), "reach": int(_num(i.get("reach", 0))),
                    "impressions": int(_num(i.get("impressions", 0))),
                    "clicks": int(_num(i.get("clicks", 0))),
                    "conversations": _action(i, "onsite_conversion.messaging_conversation_started_7d",
                                             "onsite_conversion.total_messaging_connection")})
    # Сначала реально тратящие, затем готовые, затем просто включённые, затем пауза.
    out.sort(key=lambda x: (x["spending"], x["armed"], x["status"] == "ACTIVE", x["spend_today"]), reverse=True)
    return {"campaigns": out, "configured": True}

def ads_set_status(cid, active):
    _ads_req("POST", str(cid), {"status": "ACTIVE" if active else "PAUSED"})
    return {"ok": True}

def ads_upload_image(b64):
    """Загрузить картинку в рекламный аккаунт, вернуть image_hash для креатива."""
    d = _ads_req("POST", _act() + "/adimages", {"bytes": b64})
    for k, v in (d.get("images") or {}).items():
        if v.get("hash"):
            return v["hash"]
    raise RuntimeError("Не удалось загрузить изображение в Meta")

_CONV_ACTIONS = ("onsite_conversion.messaging_conversation_started_7d",
                 "onsite_conversion.total_messaging_connection")
def _ins_conv(i):
    return sum(int(_num(a.get("value"))) for a in (i.get("actions") or [])
               if a.get("action_type") in _CONV_ACTIONS)

# Периоды для отчётов/анализа. Ключ Meta → человеческая подпись (используется и на фронте).
ADS_PERIODS = [
    ("today", "Сегодня"), ("yesterday", "Вчера"),
    ("last_7d", "7 дней"), ("last_14d", "14 дней"), ("last_30d", "30 дней"),
    ("last_90d", "90 дней"),
    ("this_month", "Этот месяц"), ("last_month", "Прошлый месяц"),
    ("maximum", "Всё время"),
]
_ADS_PERIOD_KEYS = {k for k, _ in ADS_PERIODS}

def _ads_date_params(period=None, since=None, until=None):
    """Параметры диапазона дат для Meta insights: свой период (time_range) или
    пресет (date_preset). По умолчанию — всё время."""
    since = (since or "").strip(); until = (until or "").strip()
    if since and until:
        return {"time_range": json.dumps({"since": since, "until": until})}
    period = (period or "").strip()
    if period in _ADS_PERIOD_KEYS:
        return {"date_preset": period}
    return {"date_preset": "maximum"}

def _ads_campaign_index():
    """id → {name, created}. Для сортировки отчёта по новизне и списка выбора кампаний."""
    idx = {}
    try:
        cc = _ads_req("GET", _act() + "/campaigns",
                      {"fields": "id,name,created_time", "limit": 200})
        for c in (cc.get("data") or []):
            idx[c.get("id")] = {"name": c.get("name") or "", "created": c.get("created_time") or ""}
    except Exception:
        pass
    return idx

def ads_report(period=None, since=None, until=None):
    """Подробный отчёт по рекламе: метрики по каждой кампании + итог + динамика по дням.
    period/since/until — выбранный диапазон (по умолчанию всё время)."""
    if not ads_on():
        return {"configured": False, "rows": [], "totals": {}, "days": []}
    dr = _ads_date_params(period, since, until)
    cur = ""
    try:
        cur = _ads_req("GET", _act(), {"fields": "currency"}).get("currency", "")
    except Exception:
        pass
    cidx = _ads_campaign_index()  # для сортировки от новых к старым
    flds = "campaign_id,campaign_name,spend,impressions,reach,clicks,ctr,cpc,cpm,frequency,actions"
    rows, tot = [], {"spend": 0.0, "impr": 0, "reach": 0, "clicks": 0, "conv": 0}
    try:
        pr = {"level": "campaign", "fields": flds, "limit": 200}; pr.update(dr)
        di = _ads_req("GET", _act() + "/insights", pr)
        for i in (di.get("data") or []):
            spend = _num(i.get("spend")); conv = _ins_conv(i)
            clicks = int(_num(i.get("clicks")))
            rows.append({"name": i.get("campaign_name"), "spend": round(spend), "impr": int(_num(i.get("impressions"))),
                         "reach": int(_num(i.get("reach"))), "clicks": clicks,
                         "ctr": round(_num(i.get("ctr")), 2), "cpc": round(_num(i.get("cpc")), 2),
                         "cpm": round(_num(i.get("cpm")), 2), "freq": round(_num(i.get("frequency")), 1),
                         "conv": conv, "cpconv": round(spend / conv, 2) if conv else 0,
                         "created": cidx.get(i.get("campaign_id"), {}).get("created", "")})
            tot["spend"] += spend; tot["impr"] += _num(i.get("impressions"))
            tot["reach"] += _num(i.get("reach")); tot["clicks"] += clicks; tot["conv"] += conv
    except Exception as e:
        return {"configured": True, "rows": [], "totals": {}, "days": [], "error": str(e), "currency": cur}
    # От новых к старым (по дате создания кампании); кампании без даты — в конец.
    rows.sort(key=lambda r: r.get("created") or "", reverse=True)
    days = []
    try:
        dp = {"fields": "spend,impressions,clicks", "time_increment": "1", "limit": 180}; dp.update(dr)
        dd = _ads_req("GET", _act() + "/insights", dp)
        days = [{"date": x.get("date_start"), "spend": round(_num(x.get("spend"))),
                 "clicks": int(_num(x.get("clicks")))} for x in (dd.get("data") or [])]
    except Exception:
        pass
    t = {"spend": round(tot["spend"]), "impr": int(tot["impr"]), "reach": int(tot["reach"]),
         "clicks": tot["clicks"], "conv": tot["conv"],
         "ctr": round(tot["clicks"] / tot["impr"] * 100, 2) if tot["impr"] else 0,
         "cpc": round(tot["spend"] / tot["clicks"], 2) if tot["clicks"] else 0,
         "cpconv": round(tot["spend"] / tot["conv"], 2) if tot["conv"] else 0}
    return {"configured": True, "rows": rows, "totals": t, "days": days, "currency": cur,
            "periods": ADS_PERIODS, "period": (period or "maximum")}

def _ads_tips(tot, series, place, ag, hours):
    """Экспертные выводы как у таргетолога: частота/CTR/цена результата/тренд CPM/время."""
    tips = []
    freq = tot.get("freq", 0); ctr = tot.get("ctr", 0)
    if freq >= 4:
        tips.append("🔴 Частота %s — один человек видит рекламу слишком часто. Аудитория выгорает: обнови креатив или расширь аудиторию." % freq)
    elif freq >= 2.5:
        tips.append("🟠 Частота %s — подходит к выгоранию. Скоро понадобится новый креатив/аудитория." % freq)
    if ctr and ctr < 0.8:
        tips.append("🔴 CTR %s%% — низкий. Обычно причина в креативе/оффере или неточной аудитории." % ctr)
    elif ctr >= 1.5:
        tips.append("🟢 CTR %s%% — хороший, объявление цепляет." % ctr)
    convp = [r for r in place if r["conv"] >= 3]
    if convp:
        best = min(convp, key=lambda r: r["cpconv"]); worst = max(convp, key=lambda r: r["cpconv"])
        tips.append("📍 Дешевле всего переписки на плейсменте <b>%s</b> (%s за переписку)." % (best["seg"], best["cpconv"]))
        if worst["seg"] != best["seg"] and best["cpconv"] and worst["cpconv"] >= best["cpconv"] * 1.5:
            tips.append("📍 Дорогой плейсмент — <b>%s</b> (%s за переписку). Стоит подумать, отключать ли его." % (worst["seg"], worst["cpconv"]))
    aud = [r for r in ag if r["conv"] >= 3]
    if aud:
        b = min(aud, key=lambda r: r["cpconv"])
        tips.append("👥 Самые дешёвые заявки от аудитории <b>%s</b> (%s за переписку)." % (b["seg"], b["cpconv"]))
    if len(series) >= 6:
        h = len(series) // 2
        a = [x["cpm"] for x in series[:h] if x["cpm"]]; b = [x["cpm"] for x in series[h:] if x["cpm"]]
        if a and b:
            am = sum(a) / len(a); bm = sum(b) / len(b)
            if bm >= am * 1.25:
                tips.append("📈 Цена показов (CPM) растёт (%s → %s) — аукцион дорожает или аудитория выгорает." % (round(am, 2), round(bm, 2)))
    hh = [x for x in hours if x["conv"] >= 2]
    if hh:
        bh = max(hh, key=lambda r: r["conv"])
        tips.append("🕒 Больше всего переписок около <b>%s</b> — можно усилить показ в это время." % bh["seg"])
    if not tips:
        tips.append("Пока мало данных для выводов — дай кампании поработать, и здесь появится подробный разбор.")
    return tips

def ads_analysis(campaign=None, period=None, since=None, until=None):
    """Профессиональный анализ рекламы (как у таргетолога): итоговые метрики, воронка,
    динамика по дням (CTR/CPM/частота/цена результата), разбивки по аудитории, плейсментам,
    площадкам, регионам, устройствам, времени суток + экспертные выводы.
    campaign — id конкретной кампании (пусто = весь аккаунт); period/since/until — диапазон."""
    if not ads_on():
        return {"configured": False}
    dr = _ads_date_params(period, since, until)
    campaign = (str(campaign).strip() if campaign else "")
    base = (campaign + "/insights") if campaign else (_act() + "/insights")
    cur = ""
    try:
        cur = _ads_req("GET", _act(), {"fields": "currency"}).get("currency", "")
    except Exception:
        pass
    FIELDS = "spend,impressions,reach,frequency,clicks,inline_link_clicks,actions"
    def bd(breakdowns=None, extra=None, limit=200):
        pr = {"fields": FIELDS, "limit": limit}; pr.update(dr)
        if breakdowns:
            pr["breakdowns"] = breakdowns
        if extra:
            pr.update(extra)
        try:
            return _ads_req("GET", base, pr, timeout=30).get("data") or []
        except Exception:
            return []
    def seg(r, label):
        spend = _num(r.get("spend")); impr = _num(r.get("impressions"))
        clicks = int(_num(r.get("clicks"))); reach = int(_num(r.get("reach")))
        lc = int(_num(r.get("inline_link_clicks"))); conv = _ins_conv(r)
        return {"seg": label, "spend": round(spend, 2), "impr": int(impr), "reach": reach,
                "clicks": clicks, "link_clicks": lc, "conv": conv,
                "ctr": round(clicks / impr * 100, 2) if impr else 0,
                "cpc": round(spend / clicks, 2) if clicks else 0,
                "cpm": round(spend / impr * 1000, 2) if impr else 0,
                "cpconv": round(spend / conv, 2) if conv else 0}
    def packbd(breakdowns, keyf, topn=12):
        rows = [seg(r, keyf(r)) for r in bd(breakdowns)]
        rows = [r for r in rows if r["seg"] and r["seg"] != "?"]
        rows.sort(key=lambda x: -x["spend"])
        return rows[:topn]
    gen = {"male": "Мужчины", "female": "Женщины", "unknown": "Не указан"}
    trow = bd() or [{}]
    tot = seg(trow[0], "Итого")
    tot["freq"] = round(_num(trow[0].get("frequency")), 2)
    tot["ctr_link"] = round(tot["link_clicks"] / tot["impr"] * 100, 2) if tot["impr"] else 0
    series = []
    for r in bd(extra={"time_increment": "1"}, limit=180):
        s = seg(r, r.get("date_start", ""))
        series.append({"date": r.get("date_start"), "spend": s["spend"], "clicks": s["clicks"],
                       "impr": s["impr"], "conv": s["conv"], "ctr": s["ctr"], "cpm": s["cpm"],
                       "freq": round(_num(r.get("frequency")), 2), "cpconv": s["cpconv"]})
    ag = packbd("age,gender", lambda r: (r.get("age", "?") + " · " + gen.get(r.get("gender"), r.get("gender", "?"))))
    plat = packbd("publisher_platform", lambda r: r.get("publisher_platform", "?"))
    place = packbd("publisher_platform,platform_position",
                   lambda r: (r.get("publisher_platform", "?") + " · " + r.get("platform_position", "?")))
    region = packbd("region", lambda r: r.get("region", "?"), topn=8)
    device = packbd("impression_device", lambda r: r.get("impression_device", "?"))
    hours = packbd("hourly_stats_aggregated_by_advertiser_time_zone",
                   lambda r: (r.get("hourly_stats_aggregated_by_advertiser_time_zone", "?") or "?")[:5], topn=24)
    hours.sort(key=lambda x: x["seg"])
    funnel = {"impr": tot["impr"], "clicks": tot["clicks"], "conv": tot["conv"],
              "ctr": tot["ctr"], "cr": round(tot["conv"] / tot["clicks"] * 100, 2) if tot["clicks"] else 0}
    tips = _ads_tips(tot, series, place, ag, hours)
    cidx = _ads_campaign_index()
    camps = [{"id": cid, "name": v["name"]} for cid, v in
             sorted(cidx.items(), key=lambda kv: kv[1].get("created") or "", reverse=True)]
    return {"configured": True, "totals": tot, "funnel": funnel, "series": series,
            "age_gender": ag, "platform": plat, "placement": place, "region": region,
            "device": device, "hours": hours, "tips": tips, "currency": cur,
            "campaigns": camps, "campaign": campaign,
            "periods": ADS_PERIODS, "period": (period or "maximum")}

def ads_create(p):
    """Полный мастер Ads Manager: Кампания → Группа объявлений → Креатив → Объявление.
    Поддержка: цель+оптимизация, бюджет (дневной/на срок, на уровне кампании/группы), ставки,
    категория рекламы, расписание, аудитория (гео/возраст/пол/языки/интересы/поведение/исключения),
    плейсменты (авто/вручную), назначение лидов, креатив (готовый пост / фото+текст+заголовок+CTA).
    Всё создаётся в статусе ПАУЗА — деньги не тратятся, пока владелец не нажмёт «Включить»."""
    if not ads_on():
        raise RuntimeError("Реклама не настроена: нужны токен Meta, рекламный аккаунт и Страница.")
    c = _ads_cfg()
    spec = ADS_OBJECTIVES.get(p.get("goal"), ADS_OBJECTIVES["traffic"])
    name = (p.get("name") or "Кампания Штурвал").strip()
    if not c["page"]:
        raise RuntimeError("Не задан ID Страницы Facebook (META_PAGE_ID).")
    # бюджет
    amount = int(round(_num(p.get("budget") or p.get("daily_budget") or 0) * ADS_CUR_MULT))
    if amount < ADS_CUR_MULT:
        raise RuntimeError("Укажите бюджет (минимум 1).")
    btype = p.get("budget_type") or "daily"            # daily | lifetime
    blevel = p.get("budget_level") or "adset"          # adset | campaign
    bfield = "daily_budget" if btype == "daily" else "lifetime_budget"
    bid_strategy = p.get("bid_strategy") or "LOWEST_COST_WITHOUT_CAP"
    cat = (p.get("special_ad_category") or "NONE").upper()
    # 1) Кампания
    camp_p = {"name": name, "objective": spec["objective"], "status": "PAUSED",
              "special_ad_categories": json.dumps([] if cat in ("", "NONE") else [cat])}
    if blevel == "campaign":
        camp_p[bfield] = amount
        camp_p["bid_strategy"] = bid_strategy
    else:
        camp_p["is_adset_budget_sharing_enabled"] = "false"
    camp_id = _ads_req("POST", _act() + "/campaigns", camp_p).get("id")
    # 2) Таргетинг
    targeting = {"age_min": int(_num(p.get("age_min")) or 18),
                 "age_max": int(_num(p.get("age_max")) or 65),
                 "targeting_automation": {"advantage_audience": 0}}
    if cat in ("", "NONE"):       # для спец-категорий пол/возраст ограничены — не трогаем
        g = p.get("gender")
        if g == "male":   targeting["genders"] = [1]
        elif g == "female": targeting["genders"] = [2]
    geo = {}
    cities = p.get("cities") or []
    countries = p.get("countries") or []
    if cities:
        geo["cities"] = [{"key": x.get("key"),
                          "radius": max(17, min(80, int(_num(x.get("radius")) or 25))),
                          "distance_unit": "kilometer"} for x in cities if x.get("key")]
    if countries:
        geo["countries"] = countries
    if not geo:
        geo = {"countries": ["KG"]}
    targeting["geo_locations"] = geo
    locales = [int(_num(x.get("key"))) for x in (p.get("locales") or []) if x.get("key")]
    if locales:
        targeting["locales"] = locales
    inc = {}
    interests = [{"id": x["id"], "name": x.get("name")} for x in (p.get("interests") or []) if x.get("id")]
    behaviors = [{"id": x["id"], "name": x.get("name")} for x in (p.get("behaviors") or []) if x.get("id")]
    if interests: inc["interests"] = interests
    if behaviors: inc["behaviors"] = behaviors
    if inc:
        targeting["flexible_spec"] = [inc]
    exclusions = [{"id": x["id"], "name": x.get("name")} for x in (p.get("exclusions") or []) if x.get("id")]
    if exclusions:
        targeting["exclusions"] = {"interests": exclusions}
    # плейсменты
    pl_keys = p.get("placements") or []
    if p.get("auto_placements", True) or not pl_keys:
        targeting["publisher_platforms"] = ["instagram", "facebook"]
    else:
        plat, fbpos, igpos = set(), [], []
        for k, pf, pos, _lbl in PLACEMENTS:
            if k in pl_keys:
                plat.add(pf)
                (fbpos if pf == "facebook" else igpos).append(pos)
        targeting["publisher_platforms"] = sorted(plat) or ["instagram", "facebook"]
        if fbpos: targeting["facebook_positions"] = fbpos
        if igpos: targeting["instagram_positions"] = igpos
    # 3) Группа объявлений
    opt = p.get("optimization_goal")
    if opt not in spec["opts"]:
        opt = spec["opts"][0]
    adset = {"name": name + " — группа", "campaign_id": camp_id, "billing_event": "IMPRESSIONS",
             "optimization_goal": opt, "targeting": json.dumps(targeting), "status": "PAUSED"}
    if blevel == "adset":
        adset[bfield] = amount
        adset["bid_strategy"] = bid_strategy
        if bid_strategy in ("LOWEST_COST_WITH_BID_CAP", "COST_CAP"):
            adset["bid_amount"] = int(round(_num(p.get("bid_amount")) * ADS_CUR_MULT)) or 100
    if p.get("start_date"):
        try: adset["start_time"] = _ads_iso(_day_bounds(p["start_date"])[0])
        except Exception: pass
    if p.get("end_date"):
        try: adset["end_time"] = _ads_iso(_day_bounds(p["end_date"])[1])
        except Exception: pass
    if btype == "lifetime" and "end_time" not in adset:
        raise RuntimeError("Для бюджета «на весь срок» укажите дату окончания.")
    if p.get("goal") == "messages":
        dest_map = {"ig_direct": "INSTAGRAM_DIRECT", "messenger": "MESSENGER", "whatsapp": "WHATSAPP"}
        adset["destination_type"] = dest_map.get(p.get("dest"), "INSTAGRAM_DIRECT")
        adset["promoted_object"] = json.dumps({"page_id": c["page"]})
    adset_id = _ads_req("POST", _act() + "/adsets", adset).get("id")
    # 4) Креатив
    ig_id = ads_ig_id()
    if p.get("post_id"):
        # Продвижение ГОТОВОГО поста инстаграма: instagram_user_id + source_instagram_media_id напрямую.
        if not ig_id:
            raise RuntimeError("Не найден инстаграм-аккаунт для продвижения поста.")
        creative_params = {"name": name + " — креатив", "instagram_user_id": str(ig_id),
                           "source_instagram_media_id": str(p["post_id"])}
    else:
        msg = (p.get("text") or "").strip()
        headline = (p.get("headline") or "").strip()
        desc = (p.get("description") or "").strip()
        cta = p.get("cta_type") or spec["cta"]
        link = (p.get("link") or "").strip() or ("https://instagram.com/" + CFG.get("IG_USERNAME") if CFG.get("IG_USERNAME") else "https://facebook.com/" + str(c["page"]))
        story = {"page_id": c["page"]}
        if ig_id:
            story["instagram_user_id"] = str(ig_id)
        link_data = {"message": msg, "link": link}
        if p.get("image_hash"): link_data["image_hash"] = p["image_hash"]
        if headline: link_data["name"] = headline
        if desc: link_data["description"] = desc
        if cta and cta != "NO_BUTTON":
            link_data["call_to_action"] = ({"type": cta} if p.get("goal") == "messages"
                                           else {"type": cta, "value": {"link": link}})
        story["link_data"] = link_data
        creative_params = {"name": name + " — креатив", "object_story_spec": json.dumps(story)}
    creative_id = _ads_req("POST", _act() + "/adcreatives", creative_params).get("id")
    # 5) Объявление
    ad_id = _ads_req("POST", _act() + "/ads",
                     {"name": name + " — объявление", "adset_id": adset_id,
                      "creative": json.dumps({"creative_id": creative_id}),
                      "status": "PAUSED"}).get("id")
    return {"ok": True, "campaign_id": camp_id, "adset_id": adset_id, "ad_id": ad_id,
            "note": "Реклама создана в статусе ПАУЗА. Проверьте и нажмите «Включить», чтобы запустить."}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj, extra=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        # сжатие: крупные JSON (дашборд аренды ~750 КБ) ужимаются в ~10 раз → ответ резче
        gz = False
        try:
            ae = self.headers.get("Accept-Encoding") or ""
        except Exception:
            ae = ""
        if "gzip" in ae and len(body) > 1024:
            body = gzip.compress(body, 5)
            gz = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Cache-Control", "no-store")
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_page(self, raw, gz, etag, cache="no-cache"):
        """HTML-страница: с ETag (повторное открытие → 304 без тела) и сжатием gzip, если
        браузер его принимает. no-cache = браузер всегда сверяется с сервером, поэтому
        новая версия кабинета видна сразу, а неизменённая не качается заново."""
        if etag and _etag_match(self.headers.get("If-None-Match"), etag):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        use_gz = gz is not None and _accepts_gzip(self.headers)
        body = gz if use_gz else raw
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", cache)
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_OPTIONS(self):
        # Предварительный запрос браузера (CORS) перед каждым запросом с заголовками входа
        # (кабинет на Vercel → сервер). Max-Age: браузер запоминает разрешение (Chrome — до 2 ч)
        # и не тратит лишний круг до сервера перед каждым запросом к тому же адресу.
        self._send(200, {}, {"Access-Control-Max-Age": "86400"})

    def do_HEAD(self):
        """HEAD (так проверяют сайт мониторинги и curl -I): раньше 501. Для страницы кабинета,
        GPS-страницы и /api/health отдаём те же заголовки, что у GET, без тела. API с данными
        по HEAD не считаем (расчёты тяжёлые) — 405 с подсказкой Allow."""
        p = self.path.split("?", 1)[0]
        if not (p == "/" or p.startswith("/index.html") or p.startswith("/gps")
                or p.startswith("/kamery") or p.startswith("/api/health")):
            self.send_response(405)
            self.send_header("Allow", "GET, POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        real = self.wfile

        class _HeadWriter(object):
            # заголовки уходят как есть, всё после них (тело) — глотаем
            swallow = False
            def write(self, b):
                return len(b) if self.swallow else real.write(b)
            def flush(self):
                try:
                    real.flush()
                except Exception:
                    pass

        w = _HeadWriter()
        self.wfile = w
        _orig_flush = self.flush_headers

        def _flush_then_swallow():
            _orig_flush()
            w.swallow = True
        self.flush_headers = _flush_then_swallow
        try:
            self.do_GET()
        finally:
            self.flush_headers = _orig_flush
            self.wfile = real

    def _user(self):
        # БЕЗОПАСНОСТЬ: если пользователи не заданы вовсе — НИКОГО не пускаем (fail-closed).
        if not USERS and not USERS_BY_LOGIN:
            return None
        pw = (self.headers.get("X-Auth") or "").strip()
        login = (self.headers.get("X-Login") or "").strip().lower()
        if login:                                  # вход логин+пароль
            u = USERS_BY_LOGIN.get(login)
            if u and _verify_pw(u.get("pw"), pw):  # хеш или старый открытый текст, в пост. время
                return u
            return None
        if pw:                                      # обратная совместимость: только пароль
            for cand in USERS.values():
                if _verify_pw(cand.get("pw"), pw):
                    return cand
        return None

    def _authed(self):
        return self._user() is not None

    def _gps_html_send(self, name="gps.html"):
        """Страница GPS-пульта (или навигатора камер kamery.html). Данных в файле нет, читаем с диска:
        в памяти процесса не держим. ETag — по размеру и времени файла: повторное открытие получает 304."""
        path = os.path.join(HERE, "..", name)
        try:
            stt = os.stat(path)
        except Exception:
            return self._send(404, {"error": "не найдено"})
        etag = 'W/"g%x-%x"' % (stt.st_size, int(stt.st_mtime))
        if _etag_match(self.headers.get("If-None-Match"), etag):
            return self._send_page(b"", None, etag)
        try:
            with open(path, "rb") as f:
                data = f.read()
        except Exception:
            return self._send(404, {"error": "не найдено"})
        gz = gzip.compress(data, 6) if _accepts_gzip(self.headers) else None
        self._send_page(data, gz, etag)

    def _gps_get(self):
        """GET /api/gps/*: обычный вход (X-Auth/X-Login) или личная ссылка (X-GPS-Key, только чтение карты)."""
        u = self._user() or _gps_view_user(self.headers.get("X-GPS-Key"))
        if not u:
            return self._send(401, {"error": "Требуется вход"})
        if not _allowed(u, self.path):
            return self._send(403, {"error": "Нет доступа к этому разделу"})
        if (u.get("company") or COMPANY_ID) != COMPANY_ID:
            return self._send(403, {"ok": False, "error": "GPS-пульт подключён только для кабинета владельца"})
        _REQ.company = COMPANY_ID
        _REQ.rent_branch = ""
        if not wia_on():
            return self._send(200, {"ok": False, "error": "GPS не подключён: нет WIALON_HOST / WIALON_TOKEN"})
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(self.path)
        sub = parsed.path[len("/api/gps/"):]
        q = parse_qs(parsed.query)
        if u.get("gps_view") and sub not in ("live", "history", "km", "unit"):
            return self._send(403, {"error": "Нет доступа к этому разделу"})
        try:
            if sub == "live":
                return self._send(200, dict(_gps_live(), now=int(time.time())))
            if sub == "status":
                return self._send(200, _gps_status())
            if sub not in ("history", "km", "unit"):
                return self._send(404, {"error": "не найдено"})
            uid = _gps_unit_arg(q)
            if uid is None:
                return self._send(400, {"ok": False, "error": "Неизвестная машина"})
            if sub == "unit":
                info = _GPS_LIVE["params"].get(uid) or {}
                return self._send(200, {"ok": True, "unit_id": uid, "t": info.get("t"), "params": info.get("p") or {}})
            if sub == "km":
                by_day = (q.get("by", [""])[0] or "") == "day"
                code, out = _gps_km(uid, (q.get("from", [""])[0] or "").strip(),
                                    (q.get("to", [""])[0] or "").strip(), by_day)
                return self._send(code, out)
            bounds = _gps_day_bounds((q.get("date", [""])[0] or "").strip())
            if not bounds:
                return self._send(400, {"ok": False, "error": "Неверная дата: история хранится %d дн." % GPS_HIST_DAYS})
            t0, t1 = bounds
            try:
                min_stop = int(q.get("min_stop", ["300"])[0])
                if q.get("from"):
                    t0 = int(q["from"][0])       # дозагрузка длинного дня с места обрыва
            except Exception:
                return self._send(400, {"ok": False, "error": "Неверный запрос"})
            if not (60 <= min_stop <= 3600) or not (bounds[0] <= t0 <= t1):
                return self._send(400, {"ok": False, "error": "Неверный запрос"})
            code, out = _gps_history(uid, t0, t1, min_stop)
            return self._send(code, out)
        except WiaReadOnly as e:
            _gps_log("readonly", e)
            return self._send(403, {"ok": False, "error": "Команды трекерам запрещены: пульт только для просмотра"})
        except Exception as e:
            _gps_log(sub, e)
            return self._send(200, {"ok": False, "error": _gps_errmsg(e)})

    def do_POST(self):
        # Приостановка за неоплату — записи тоже закрыты (см. PAY_LOCK).
        if PAY_LOCK and self.path.startswith("/api/"):
            return self._send(402, {"error": PAY_LOCK_MSG, "paylock": PAY_LOCK_MSG})
        # Bizmart: добавить пост в очередь
        if self.path.startswith("/api/bizmart/queue"):
            user = self._user()
            if not user:
                return self._send(401, {"error": "не авторизован"})
            if not supa_on():
                return self._send(503, {"error": "Supabase не настроен"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                p = json.loads(self.rfile.read(length)) if length else {}
            except Exception:
                return self._send(400, {"error": "неверный JSON"})
            action = p.get("action", "add")
            if action == "delete":
                rid = p.get("id")
                if not rid:
                    return self._send(400, {"error": "нет id"})
                _supa("DELETE", "bizmart_post_queue", "?id=eq.%s" % rid)
                return self._send(200, {"ok": True})
            if action == "retry":
                rid = p.get("id")
                if not rid:
                    return self._send(400, {"error": "нет id"})
                _supa("PATCH", "bizmart_post_queue", "?id=eq.%s" % rid,
                      {"status": "queued", "error": None})
                return self._send(200, {"ok": True})
            # action == "add"
            row = {
                "scheduled_at": p.get("scheduled_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "media_type": (p.get("media_type") or "PHOTO").upper(),
                "media_url": p.get("media_url") or "",
                "cover_url": p.get("cover_url") or None,
                "caption": p.get("caption") or "",
                "ig_account_id": p.get("ig_account_id") or biz_default_ig_id(),
                "tg_channel": p.get("tg_channel") or None,
                "status": "queued",
            }
            if not row["media_url"]:
                return self._send(400, {"error": "нет media_url"})
            result = _supa("POST", "bizmart_post_queue", "", row)
            return self._send(200, {"ok": True, "row": result[0] if result else {}})
        # Instagram webhook — ПУБЛИЧНЫЙ (Meta шлёт события без нашего логина). Отвечаем быстро 200.
        if self.path.startswith("/api/ig/webhook"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length) if length else b""
            except Exception:
                raw = b""
            # БЕЗОПАСНОСТЬ: проверяем подпись Meta (HMAC-SHA256 от сырого тела с IG_APP_SECRET).
            # fail-closed: если секрет НЕ задан — отклоняем (иначе любой мог бы слать боту фейки).
            secret = CFG.get("IG_APP_SECRET", "")
            if not secret:
                print("[ig/webhook] WARN: IG_APP_SECRET не задан — событие отклонено (нельзя проверить подпись)")
                self.send_response(403); self.end_headers(); return
            sig = self.headers.get("X-Hub-Signature-256", "")
            expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
            if not (sig and hmac.compare_digest(expected, sig)):
                self.send_response(403); self.end_headers(); return   # поддельный запрос
            try:
                evt = json.loads(raw or b"{}")
            except Exception:
                evt = {}
            try:
                ig_store_event(evt)
            except Exception:
                pass
            self.send_response(200); self.send_header("Content-Type", "text/plain")
            self.end_headers(); self.wfile.write(b"EVENT_RECEIVED"); return
        # WhatsApp webhook — ПУБЛИЧНЫЙ (Meta шлёт события без нашего логина). Отвечаем быстро 200.
        if self.path.startswith("/api/wa/webhook"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length) if length else b""
            except Exception:
                raw = b""
            # БЕЗОПАСНОСТЬ: проверяем подпись Meta (HMAC-SHA256 от сырого тела).
            # WA_APP_SECRET, а если не задан — IG_APP_SECRET (обычно то же приложение Meta).
            # fail-closed: без секрета отклоняем событие.
            secret = CFG.get("WA_APP_SECRET", "") or CFG.get("IG_APP_SECRET", "")
            if not secret:
                print("[wa/webhook] WARN: WA_APP_SECRET/IG_APP_SECRET не заданы — событие отклонено")
                self.send_response(403); self.end_headers(); return
            sig = self.headers.get("X-Hub-Signature-256", "")
            expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
            if not (sig and hmac.compare_digest(expected, sig)):
                self.send_response(403); self.end_headers(); return   # поддельный запрос
            try:
                evt = json.loads(raw or b"{}")
            except Exception:
                evt = {}
            try:
                wa_store_event(evt)
            except Exception:
                pass
            self.send_response(200); self.send_header("Content-Type", "text/plain")
            self.end_headers(); self.wfile.write(b"EVENT_RECEIVED"); return
        if self.path == "/api/tg/sendreport":
            user = self._user()
            if not user:
                return self._send(401, {"error": "Требуется вход"})
            try:
                _length = int(self.headers.get("Content-Length", 0))
                body_obj = json.loads(self.rfile.read(_length) or b"{}") if _length else {}
            except Exception:
                return self._send(400, {"error": "неверный JSON"})
            report = body_obj.get("report", {})
            chat_id = CFG.get("TG_REPORT_GROUP", "")
            bot_token = CFG.get("TG_BOT_TOKEN", "")
            if not chat_id or not bot_token:
                return self._send(400, {"error": "TG_REPORT_GROUP или TG_BOT_TOKEN не настроены"})
            # Форматируем отчёт — обычным текстом, в стиле, каким кассиры писали его вручную
            # (без Markdown: имена товаров/статей могут содержать *_ и т.п.).
            def _n(x):
                try:
                    return float(x or 0)
                except Exception:
                    return 0.0
            def _fmt(x):
                return "{:,.0f}".format(_n(x)).replace(",", ".")

            date_str = report.get("date", "")
            kassas = report.get("kassas", [])
            lines = [date_str, "", "     Bizmart🐫 (%d)" % len(kassas), ""]

            # "Общий" — настоящий итог (сумма ВСЕХ способов оплаты), не путать с "Наличные"
            # (бывший "Общий" = наличные из 1С). Соответствует RPT_FIELDS во фронтенде
            # (itog + obshiy переименован в "Наличные").
            PAY_FIELDS = [
                ("obshiy", "Наличные"), ("mbank", "Мбанк пер"), ("optima1", "Оптима 1"),
                ("optima2", "Оптима 2"), ("zero", "ЗЕРО"),
                ("cash2u", "Cash2u"), ("onl_per", "Онл.пер"),
                ("onl_nal", "Онл.нал"), ("payda", "PAIDA опти"), ("m_plus", "М+"),
            ]
            def _written_itog(rec):
                return _n(rec.get("itog"))
            for k in kassas:
                name = k.get("name", "Касса")
                lines.append(name + (" ✅" if k.get("status") else ""))
                lines.append("")
                lines.append("Общий-%s" % _fmt(_written_itog(k)))
                for key, label in PAY_FIELDS:
                    lines.append("%s-%s" % (label, _fmt(k.get(key, 0))))
                lines.append("Остаток-%s" % _fmt(k.get("ostatok", 0)))
                lines.append("")
                lines.append("")

            def _section(rows, title):
                if not rows:
                    return
                lines.append("📍 %s📍" % title)
                lines.append("")
                for r in rows:
                    nm = r.get("name", "")
                    sm = r.get("sum", 0)
                    if nm or sm:
                        lines.append("%s-%s" % (_fmt(sm), nm or "—"))
                lines.append("")
                lines.append("(%s)" % _fmt(sum(_n(r.get("sum")) for r in rows)))
                lines.append("")
                lines.append("")
            _section(report.get("rashod_rows", []), "РАСХОДДОР")
            _section(report.get("avans_rows", []), "Аванс")
            _section(report.get("oplata_rows", []), "Оплата за товар")
            _section(report.get("fond_rows", []), "Фонд")

            lines.append("Общий-%s" % _fmt(sum(_written_itog(k) for k in kassas)))
            for key, label in PAY_FIELDS:
                lines.append("%s-%s" % (label, _fmt(sum(_n(k.get(key)) for k in kassas))))
            lines.append("Остаток-%s" % _fmt(sum(_n(k.get("ostatok")) for k in kassas)))
            lines.append("")
            lines.append("Счетчик-%s" % _fmt(report.get("schetchik", 0)))
            lines.append("Н" + ("✅" if report.get("n_status") else ""))

            # Изъятие считается по формуле (Наличные − Расходы − Авансы − Оплата − Фонд −
            # Остаток) — Остаток и Общий вписывают вручную по каждой кассе.
            obschiy_total = sum(_written_itog(k) for k in kassas)
            ostatok_sum = sum(_n(k.get("ostatok")) for k in kassas)
            izyatie = (obschiy_total - sum(_n(r.get("sum")) for r in report.get("rashod_rows", []))
                       - sum(_n(r.get("sum")) for r in report.get("avans_rows", []))
                       - sum(_n(r.get("sum")) for r in report.get("oplata_rows", []))
                       - sum(_n(r.get("sum")) for r in report.get("fond_rows", []))
                       - ostatok_sum)
            lines.append("")
            lines.append("")
            lines.append("🧮 Схождение")
            lines.append("Остаток-%s" % _fmt(ostatok_sum))
            lines.append("Изъятие-%s" % _fmt(izyatie))
            nalichnye_izyatie = _n(report.get("nalichnye_total"))
            mbank_izyatie = _n(report.get("mbank_total"))
            izyatie_split = nalichnye_izyatie + mbank_izyatie
            split_diff = izyatie_split - izyatie
            lines.append("Наличные - %s мбанк-%s" % (_fmt(nalichnye_izyatie), _fmt(mbank_izyatie)))
            if abs(split_diff) < 1:
                lines.append("✅ Сходится")
            else:
                lines.append("⚠️ Не сходится: %s %s" % ("излишек" if split_diff > 0 else "недостача",
                                                          _fmt(abs(split_diff))))

            # Сверка с 1С: кассиры пишут способы оплаты сами (руками), тут сравниваем
            # написанное с реальными суммами из чеков — берём их САМИ (не из того, что
            # прислал клиент), иначе кассир мог бы подправить и auto_pay в запросе.
            try:
                real_pay = rpt_auto_data_for_date(date_str).get("pay", {})
            except Exception:
                real_pay = {}
            discrepancies = []
            for k in kassas:
                m = re.search(r"\d+", k.get("name", ""))
                row = real_pay.get(int(m.group())) if m else None
                if not row:
                    continue
                for key, label in PAY_FIELDS:
                    written = _n(k.get(key))
                    real = _n(row.get(key))
                    if abs(written - real) >= 1:
                        discrepancies.append((k.get("name", "Касса"), label, written, real))
                real_total = sum(_n(row.get(key)) for key, _ in PAY_FIELDS)
                written_total = _written_itog(k)
                if abs(written_total - real_total) >= 1:
                    discrepancies.append((k.get("name", "Касса"), "Общий", written_total, real_total))
            if discrepancies:
                lines.append("")
                lines.append("")
                lines.append("⚠️ Расхождения с 1С")
                for name, label, written, real in discrepancies:
                    lines.append("%s, %s: написано %s, по факту %s" % (
                        name, label, _fmt(written), _fmt(real)))

            loss_items = report.get("loss_items", [])
            if loss_items:
                lines.append("")
                lines.append("")
                lines.append("📍 Контроль потерь📍")
                lines.append("")
                for it in loss_items:
                    lines.append("%s x%s-%s" % (it.get("name", ""), it.get("qty", 0), _fmt(it.get("sale", 0))))
                lines.append("")
                lines.append("(-%s)" % _fmt(sum(_n(it.get("cost")) for it in loss_items)))

            text = "\n".join(lines)
            import urllib.request as _ur
            tg_url = "https://api.telegram.org/bot%s/sendMessage" % bot_token
            tg_payload = json.dumps({"chat_id": chat_id, "text": text}).encode()
            req2 = _ur.Request(tg_url, data=tg_payload, headers={"Content-Type":"application/json"}, method="POST")
            try:
                resp2 = _ur.urlopen(req2, timeout=10)
                resp_body = json.loads(resp2.read())
                return self._send(200, {"ok": True, "tg": resp_body})
            except Exception as ex:
                return self._send(500, {"error": str(ex)})
        if self.path.startswith("/api/tg/webhook"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length) if length else b""
            except Exception:
                raw = b""
            secret = CFG.get("TG_WEBHOOK_SECRET", "")
            if secret:
                got = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
                if not hmac.compare_digest(secret, got or ""):
                    self.send_response(403); self.end_headers(); return
            try:
                evt = json.loads(raw or b"{}")
            except Exception:
                evt = {}
            try:
                tg_store_event(evt)
            except Exception:
                pass
            self.send_response(200); self.send_header("Content-Type", "text/plain")
            self.end_headers(); self.wfile.write(b"OK"); return
        if self.path.startswith("/api/"):
            u = self._user()
            if not u:
                return self._send(401, {"error": "Требуется вход"})
            if not _allowed(u, self.path):
                return self._send(403, {"error": "Нет доступа к этому разделу"})
            _REQ.company = u.get("company") or COMPANY_ID
            _REQ.rent_branch = ""        # сбрасываем на каждом запросе: поток переиспользуется
        if self.path.startswith("/api/rent"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            try:
                _u = self._user() or {}
                _co = _u.get("company") or COMPANY_ID
                _REQ.rent_branch = str(body.get("br") or "").strip()   # какой прокат правим
                res = rent_apply(body.get("action"), body, _co, _u)
            except Exception as e:
                return self._send(500, {"error": "Не удалось сохранить: %s" % e})
            if isinstance(res, dict) and res.get("error"):
                return self._send(400, res)
            return self._send(200, res)
        if self.path.startswith("/api/send"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            cid = body.get("chatId"); text = (body.get("text") or "").strip()
            if not cid or not text:
                return self._send(400, {"error": "нужны chatId и text"})
            try:
                chatplace_call("chats_open", {"chatId": cid})    # берём диалог на себя (пауза ИИ)
                chatplace_call("chats_send_message", {"chatId": cid, "text": text})
            except Exception as e:
                return self._send(200, {"ok": False, "error": "ChatPlace: " + str(e)})
            _cache.pop("chats", None)                            # сбросить кэш списка
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/ig/reply"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or ""); cust = str(body.get("customer_id") or "")
            text = (body.get("text") or "").strip()
            if not acc or not cust or not text:
                return self._send(400, {"error": "нужны account_id, customer_id и text"})
            if not _ig_account_owned(acc):
                return self._send(403, {"error": "Этот аккаунт Instagram вам не принадлежит"})
            try:
                ig_reply(acc, cust, text)
            except Exception as e:
                return self._send(200, {"ok": False, "error": "Instagram: " + str(e)})
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/ig/media"):
            # Оператор отправляет клиенту в Instagram голосовое/фото/файл (data_b64 — содержимое).
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or ""); cust = str(body.get("customer_id") or "")
            mime = (body.get("mime") or "").strip()
            # тип берём по mime — у Instagram нет типа "sticker" (webp тоже должен идти как image)
            mtype = ig_media_type(mime) if mime else ((body.get("type") or "file").strip())
            if mtype == "sticker":
                mtype = "image"
            b64 = body.get("data_b64") or ""
            if not acc or not cust or not b64:
                return self._send(400, {"error": "нужны account_id, customer_id и data_b64"})
            if not _ig_account_owned(acc):
                return self._send(403, {"error": "Этот аккаунт Instagram вам не принадлежит"})
            try:
                data = base64.b64decode(b64)
            except Exception:
                return self._send(400, {"error": "плохие данные файла"})
            if len(data) > 25 * 1024 * 1024:
                return self._send(200, {"ok": False, "error": "Файл больше 25 МБ."})
            try:
                tok = _ig_outmedia_put(data, mime or "application/octet-stream")
                proto = (self.headers.get("X-Forwarded-Proto") or "https").split(",")[0].strip()
                host = self.headers.get("Host") or ""
                media_url = proto + "://" + host + "/api/ig/outmedia?k=" + tok
                ig_reply_media(acc, cust, media_url, mtype, mime=mime)
            except urllib.error.HTTPError as e:
                try:
                    det = json.loads(e.read().decode() or "{}").get("error", {}).get("message", "")
                except Exception:
                    det = str(e)
                return self._send(200, {"ok": False, "error": "Instagram: " + (det or str(e))})
            except Exception as e:
                return self._send(200, {"ok": False, "error": "Instagram: " + str(e)})
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/wa/botreply"):
            # Форсировать ответ ИИ-бота этому клиенту WhatsApp сейчас (даже если раньше отвечал человек).
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or ""); cust = str(body.get("customer_id") or "")
            if not acc or not cust:
                return self._send(400, {"error": "нужны account_id и customer_id"})
            if not _wa_account_owned(acc):
                return self._send(403, {"error": "Этот номер WhatsApp вам не принадлежит"})
            try:
                wabot_handle(cust, acc, fallback=True)   # fallback=True: отвечает, если последнее — от клиента, минуя хендофф
            except Exception as e:
                return self._send(200, {"ok": False, "error": "Бот: " + str(e)})
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/wa/reply"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or ""); cust = str(body.get("customer_id") or "")
            text = (body.get("text") or "").strip()
            if not acc or not cust or not text:
                return self._send(400, {"error": "нужны account_id, customer_id и text"})
            if not _wa_account_owned(acc):
                return self._send(403, {"error": "Этот номер WhatsApp вам не принадлежит"})
            try:
                wa_reply(acc, cust, text)
            except Exception as e:
                return self._send(200, {"ok": False, "error": "WhatsApp: " + str(e)})
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/tg/reply"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or _tg_acct()); cust = str(body.get("customer_id") or "")
            text = (body.get("text") or "").strip()
            if not cust or not text:
                return self._send(400, {"error": "нужны customer_id и text"})
            try:
                tg_reply(acc, cust, text)
            except Exception as e:
                return self._send(200, {"ok": False, "error": "Telegram: " + str(e)})
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/tg/broadcast"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            text = (body.get("text") or "").strip()
            try:
                limit = max(1, min(int(body.get("limit") or 500), 500))
            except Exception:
                limit = 500
            if not text:
                return self._send(400, {"error": "Введите текст рассылки"})
            try:
                return self._send(200, tg_broadcast(text, limit=limit, only=(body.get("only") or None)))
            except Exception as e:
                return self._send(500, {"error": "Рассылка не удалась: %s" % e})
        if self.path.startswith("/api/wa/template"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or ""); cust = str(body.get("customer_id") or "")
            tpl = (body.get("template") or "bizmart_reengage_ru").strip()
            lang = (body.get("lang") or "ru").strip()
            preview = (body.get("preview") or "").strip()
            if not acc or not cust:
                return self._send(400, {"error": "нужны account_id и customer_id"})
            if not _wa_account_owned(acc):
                return self._send(403, {"error": "Этот номер WhatsApp вам не принадлежит"})
            try:
                wa_reply_template(acc, cust, tpl, lang, preview=preview)
            except Exception as e:
                return self._send(200, {"ok": False, "error": "WhatsApp: " + str(e)})
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/wa/read"):
            # Отметить последнее входящее сообщение клиента прочитанным
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or ""); cust = str(body.get("customer_id") or "")
            if not acc or not cust:
                return self._send(400, {"error": "нужны account_id и customer_id"})
            if not _wa_account_owned(acc):
                return self._send(403, {"error": "Этот номер WhatsApp вам не принадлежит"})
            try:
                rows = _supa("GET", "wa_inbox",
                             "?company_id=eq.%s&sender_id=eq.%s&recipient_id=eq.%s&direction=eq.in"
                             "&order=ts.desc&limit=1&select=mid"
                             % (_q(_req_company()), _q(cust), _q(acc)))
                mid = (rows[0].get("mid") if rows else "") or ""
                if mid:
                    wa_mark_read(acc, mid)
            except Exception:
                pass
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/wa/media"):
            # Оператор отправляет клиенту файл/фото/видео/голосовое (data_b64 — содержимое файла).
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            acc = str(body.get("account_id") or ""); cust = str(body.get("customer_id") or "")
            mime = (body.get("mime") or "").strip()
            mtype = (body.get("type") or wa_media_type(mime)).strip()
            fname = (body.get("filename") or "file").strip()
            cap = (body.get("caption") or "").strip()
            b64 = body.get("data_b64") or ""
            if not acc or not cust or not b64:
                return self._send(400, {"error": "нужны account_id, customer_id и data_b64"})
            if not _wa_account_owned(acc):
                return self._send(403, {"error": "Этот номер WhatsApp вам не принадлежит"})
            # голосовые/аудио: WhatsApp принимает только ogg/mp3/mp4/aac/amr (НЕ webm от Chrome)
            if mtype == "audio" and not any(mime.startswith(x) for x in WA_AUDIO_OK):
                return self._send(200, {"ok": False, "error":
                    "Этот браузер записал голосовое в формате, который WhatsApp не принимает (нужен OGG/Opus). "
                    "Запишите в Safari или Firefox, либо прикрепите готовый аудиофайл."})
            try:
                data = base64.b64decode(b64)
            except Exception:
                return self._send(400, {"error": "плохие данные файла"})
            if len(data) > 16 * 1024 * 1024:
                return self._send(200, {"ok": False, "error": "Файл больше 16 МБ — WhatsApp не примет."})
            try:
                media_id = wa_upload_media(acc, data, mime, fname)
                if not media_id:
                    return self._send(200, {"ok": False, "error": "Meta не приняла файл (нет media_id)."})
                wa_reply_media(acc, cust, mtype, media_id, caption=cap, filename=fname, mime=mime)
            except urllib.error.HTTPError as e:
                try:
                    det = json.loads(e.read().decode() or "{}").get("error", {}).get("message", "")
                except Exception:
                    det = str(e)
                return self._send(200, {"ok": False, "error": "WhatsApp: " + (det or str(e))})
            except Exception as e:
                return self._send(200, {"ok": False, "error": "WhatsApp: " + str(e)})
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/ig/bot"):
            u = self._user(); secs = u.get("sections", []) if u else []
            if not (u and ("all" in secs or "chats" in secs)):
                return self._send(403, {"error": "Только владелец или менеджер чатов"})
            if self.path.startswith("/api/ig/bot/learn"):
                try:
                    return self._send(200, igbot_learn())
                except Exception as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            if self.path.startswith("/api/ig/bot/source/del"):
                return self._send(200, igbot_source_del(body.get("url")))
            if self.path.startswith("/api/ig/bot/source"):
                try:
                    return self._send(200, igbot_fetch_source(body.get("url")))
                except Exception as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            if self.path.startswith("/api/ig/bot/errors/clear"):
                kv_save("igbot_errors", [])
                return self._send(200, {"ok": True})
            return self._send(200, {"ok": True, "settings": _igbot_set(body)})
        if self.path.startswith("/api/ig/broadcast"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            text = (body.get("text") or "").strip()
            account = (body.get("account") or "all")
            try:
                limit = int(body.get("limit") or 500)
            except Exception:
                limit = 500
            limit = max(1, min(limit, 500))
            if not text:
                return self._send(400, {"error": "Введите текст рассылки"})
            try:
                return self._send(200, ig_broadcast(text, account, limit=limit, only=(body.get("only") or None)))
            except Exception as e:
                return self._send(500, {"error": "Рассылка не удалась: %s" % e})
        if self.path.startswith("/api/wa/broadcast"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            text = (body.get("text") or "").strip()
            account = (body.get("account") or "all")
            template = (body.get("template") or "").strip()
            try:
                limit = int(body.get("limit") or 500)
            except Exception:
                limit = 500
            limit = max(1, min(limit, 500))
            try:
                days = int(body.get("days") or 0)
            except Exception:
                days = 0
            # Режим «по списку номеров» — холодные номера, переписки не было (только шаблон).
            numbers = body.get("numbers") or None
            if numbers:
                if not template:
                    return self._send(400, {"error": "Для номеров без переписки нужен одобренный шаблон WhatsApp."})
                try:
                    return self._send(200, wa_broadcast_numbers(numbers, template,
                        lang=(body.get("lang") or "ru"),
                        account=(None if account == "all" else account),
                        limit=max(1, min(limit, 1000)), preview=text))
                except Exception as e:
                    return self._send(500, {"error": "Рассылка не удалась: %s" % e})
            if not text and not template:
                return self._send(400, {"error": "Введите текст рассылки"})
            try:
                return self._send(200, wa_broadcast(text, account, limit=limit, template=template, min_silent_days=max(0, days), only=(body.get("only") or None)))
            except Exception as e:
                return self._send(500, {"error": "Рассылка не удалась: %s" % e})
        if self.path.startswith("/api/ads/"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            try:
                if self.path.startswith("/api/ads/create"):
                    return self._send(200, ads_create(body))
                if self.path.startswith("/api/ads/pause"):
                    return self._send(200, ads_set_status(body.get("id"), bool(body.get("active"))))
                if self.path.startswith("/api/ads/upload"):
                    b64 = body.get("image_b64") or ""
                    if "," in b64[:64] and b64[:5] == "data:":
                        b64 = b64.split(",", 1)[1]
                    if not b64:
                        return self._send(400, {"error": "Нет изображения"})
                    return self._send(200, {"ok": True, "image_hash": ads_upload_image(b64)})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
            return self._send(404, {"error": "неизвестный метод рекламы"})
        if self.path.startswith("/api/add-product"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"ok": False, "error": "плохой запрос"})
            title = (body.get("title") or "").strip()
            if not title:
                return self._send(400, {"ok": False, "error": "Нужно название товара"})
            _co = (self._user() or {}).get("company") or COMPANY_ID
            if _co != BIZMART_ID:
                return self._send(200, {"ok": False,
                    "error": "Добавление товара для Wildberries пока не подключено — карточки создаются в кабинете WB, здесь появятся автоматически."})
            payload = {
                "TITLE": title,
                "CATEGORY_ID": (body.get("category_id") or "").strip(),
                "PRICE": body.get("price") or 0,
                "PURCHASE_PRICE": body.get("cost") or 0,
                "MEASURE": (body.get("measure") or "шт").strip(),
                "BARCODE": (body.get("barcode") or "").strip(),
                "ARTICLE": (body.get("article") or "").strip(),
                "QUANTITY": body.get("qty") or 0,
            }
            return self._send(200, yaros_create_good(payload))
        if self.path.startswith("/api/bot-feedback"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"ok": False, "error": "плохой запрос"})
            fixes = body.get("fixes") or []
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            for f in fixes:
                f["received_at"] = stamp
                BOT_FEEDBACK.append(f)
            # дозапись в файл (на бесплатном Render диск временный, но в пределах сессии сохранится)
            try:
                with open("bot_feedback.log", "a", encoding="utf-8") as fh:
                    for f in fixes:
                        fh.write(json.dumps(f, ensure_ascii=False) + "\n")
            except Exception:
                pass
            # ГЛАВНОЕ: складываем правки в «указания владельца» — бот будет реально им следовать
            # (хранится отдельно от авто-базы знаний, поэтому авто-обучение их не сотрёт).
            added = 0
            try:
                blocks = []
                for f in fixes:
                    w = (f.get("wrong") or "").strip()
                    rgt = (f.get("right") or "").strip()
                    note = (f.get("note") or "").strip()
                    if not rgt:
                        continue
                    b = ""
                    if w:
                        b += "❌ Так бот отвечал НЕВЕРНО: " + w + "\n"
                    b += "✅ Отвечай так: " + rgt + "\n"
                    if note:
                        b += "📝 " + note + "\n"
                    blocks.append(b)
                if blocks:
                    s = _igbot_get()
                    teach = ((s.get("teach") or "") + "\n" + "\n".join(blocks)).strip()
                    if len(teach) > 15000:
                        teach = teach[-15000:]
                    _igbot_set({"teach": teach})
                    added = len(blocks)
            except Exception as e:
                _igbot_log_error("Обучение (правки владельца)", str(e))
            return self._send(200, {"ok": True, "saved": len(fixes), "applied": added, "total": len(BOT_FEEDBACK)})
        if self.path.startswith("/api/assistant"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            q = (body.get("question") or "").strip()
            if not q:
                return self._send(400, {"error": "пустой вопрос"})
            return self._send(200, ai_answer(q, body.get("crm"), body.get("history"), self._user()))
        if self.path.startswith("/api/payroll"):
            u = self._user()
            secs = u.get("sections", []) if u else []
            if not (u and ("all" in secs or "hr" in secs)):   # владелец или HR-менеджер
                return self._send(403, {"error": "Только владелец/HR может отмечать явку и зарплаты"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            action = body.get("action")
            login = (body.get("login") or "").strip().lower()
            name = (body.get("name") or "").strip()
            tu = USERS_BY_LOGIN.get(login) if login else None
            if not tu:
                tu = user_by_name(name)
            if not tu:
                return self._send(400, {"error": "сотрудник не найден"})
            co = u.get("company") or COMPANY_ID
            if (tu.get("company") or COMPANY_ID) != co:   # чужую компанию не трогаем
                return self._send(403, {"error": "Это сотрудник другой компании"})
            r = payroll_rec(_pkey(tu), co)
            days = r.get("days") or {}
            hrs = r.get("hours") or {}
            vids = r.get("videos") or {}
            today = _today_str()
            # дата отметки: можно отметить любой день месяца (для календаря); по умолчанию сегодня
            day = (body.get("date") or "").strip()
            if not (len(day) == 10 and day[4] == "-" and day[7] == "-"):
                day = today
            amt = float(body.get("amount") or 0)
            if action == "present":
                days[day] = "p"
            elif action == "absent":           # «не пришёл»
                days[day] = "a"
            elif action == "unpresent":        # снять отметку за день
                days.pop(day, None)
            elif action == "set_days":         # массово сохранить календарь (правки копятся на фронте, шлются разом)
                nd = body.get("days")
                if not isinstance(nd, dict):
                    return self._send(400, {"error": "нужен список дней"})
                days = {k: ("p" if vv == "p" else "a")
                        for k, vv in nd.items()
                        if isinstance(k, str) and len(k) == 10 and k[4] == "-" and vv in ("p", "a")}
            elif action == "advance":          # ДОБАВИТЬ к авансу
                r["advance"] = round(float(r.get("advance") or 0) + amt)
            elif action == "bonus":            # ДОБАВИТЬ к премии
                r["bonus"] = round(float(r.get("bonus") or 0) + amt)
            elif action == "set_advance":      # ЗАДАТЬ аванс (редактирование/исправление)
                r["advance"] = round(amt)
            elif action == "set_bonus":        # ЗАДАТЬ премию (редактирование/исправление)
                r["bonus"] = round(amt)
            elif action == "set_hours":        # ЗАДАТЬ часы за день (почасовая оплата)
                h = float(body.get("hours") or 0)
                if h <= 0:
                    hrs.pop(day, None)         # 0 часов = снять отметку
                else:
                    hrs[day] = round(h, 2)
                r["hours"] = hrs
            elif action == "set_videos":       # ЗАДАТЬ число видео за день (мобилографы)
                n = int(float(body.get("videos") or 0))
                if n <= 0:
                    vids.pop(day, None)
                else:
                    vids[day] = n
                r["videos"] = vids
            else:
                return self._send(400, {"error": "неизвестное действие"})
            r["days"] = days
            r["hours"] = hrs
            r["videos"] = vids
            r["present_days"] = _present_in_month(days, _cur_month())
            r["last_present"] = today if days.get(today) == "p" else r.get("last_present", "")
            payroll_upsert(r)
            _cm, _pf, _dp = rent_commissions(tu.get("company"))
            _c = _cm.get((tu.get("name") or "").strip(), 0) or _cm.get((tu.get("login") or "").strip(), 0)
            _cp = _pf.get((tu.get("name") or "").strip(), _pf.get((tu.get("login") or "").strip(), _dp))
            return self._send(200, {"ok": True, "view": payroll_view(tu, r, _c, _cp, rent_fx(tu.get("company")))})
        if self.path.startswith("/api/deptplan"):
            u = self._user(); secs = u.get("sections", []) if u else []
            if not (u and ("all" in secs or "hr" in secs)):   # планы отделов — владелец и HR/Кадры
                return self._send(403, {"error": "Менять план может только владелец или HR"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            dep = (body.get("department") or "").strip(); action = body.get("action")
            if not dep:
                return self._send(400, {"error": "нет отдела"})
            co = u.get("company") or COMPANY_ID
            r = dept_plan_rec(dep, co)
            if action == "setplan":
                r["plan_day"] = round(float(body.get("plan_day") or 0))
            elif action == "setfact":
                facts = r.get("facts") or {}
                facts[_today_str()] = round(float(body.get("fact") or 0))
                r["facts"] = facts
            else:
                return self._send(400, {"error": "неизвестное действие"})
            dept_plan_upsert(r)
            return self._send(200, {"ok": True, "departments": dept_plan_all(co)})
        if self.path.startswith("/api/team"):
            u = self._user(); secs = u.get("sections", []) if u else []
            _isown = bool(u and ("all" in secs or u.get("owner")))
            _co_t = (u.get("company") if u else None) or COMPANY_ID
            # Команду РЕДАКТИРУЕТ владелец; HR-менеджер магазина — тоже. В кабинете проката
            # (другая компания) изменять сотрудников может ТОЛЬКО владелец (админ — нет).
            if not (u and (_isown or (_co_t == COMPANY_ID and "hr" in secs))):
                return self._send(403, {"error": "Изменять сотрудников может только владелец"})
            if not supa_on():
                return self._send(503, {"error": "База не настроена — добавление недоступно"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            action = body.get("action")
            co = u.get("company") or COMPANY_ID
            try:
                if action == "add":
                    name = (body.get("name") or "").strip()
                    if not name:
                        return self._send(400, {"error": "Впишите имя сотрудника"})
                    login = (body.get("login") or "").strip() or _unique_login(_slug_login(name))
                    if login.lower() in USERS_BY_LOGIN:
                        return self._send(400, {"error": "Логин «%s» уже занят — укажите другой" % login})
                    secs_in = body.get("sections")
                    if not secs_in:
                        secs_in = ["myday"]
                    _newpw = (body.get("pw") or "").strip()
                    row = _emp_row(login, company=co, name=name,
                                   role=(body.get("role") or "").strip(),
                                   department=(body.get("department") or "").strip(),
                                   phone=(body.get("phone") or "").strip(),
                                   pw=(_hash_pw(_newpw) if _newpw else ""),
                                   sections=secs_in,
                                   video_rate=round(float(body.get("video_rate") or 0)),
                                   salary_month=round(float(body.get("salary_month") or 0)))
                    team_save(row)
                    return self._send(200, {"ok": True, "login": login})
                # для остальных действий нужен существующий сотрудник
                login = (body.get("login") or "").strip()
                tu = USERS_BY_LOGIN.get(login.lower()) if login else None
                if not tu and (body.get("name") or "").strip():
                    tu = user_by_name((body.get("name") or "").strip())
                    login = tu.get("login", "") if tu else ""
                if not tu or not login:
                    return self._send(400, {"error": "Сотрудник не найден"})
                if (tu.get("company") or COMPANY_ID) != co:   # чужую компанию не трогаем
                    return self._send(403, {"error": "Это сотрудник другой компании"})
                if "all" in tu.get("sections", []):
                    return self._send(400, {"error": "Владельца нельзя менять отсюда"})
                if action == "set_salary":
                    team_save(_emp_row(login, company=co,
                                       salary_month=round(float(body.get("salary_month") or 0))))
                    return self._send(200, {"ok": True})
                elif action == "update":
                    over = {}
                    for k in ("name", "role", "department", "phone"):
                        if k in body:
                            over[k] = (body.get(k) or "").strip()
                    if "salary_month" in body:
                        over["salary_month"] = round(float(body.get("salary_month") or 0))
                    if "video_rate" in body:
                        over["video_rate"] = round(float(body.get("video_rate") or 0))
                    if "sections" in body and body.get("sections"):
                        over["sections"] = body.get("sections")
                    if "pw" in body and (body.get("pw") or "").strip():
                        _np = (body.get("pw") or "").strip()
                        if len(_np) < 4:
                            return self._send(400, {"error": "Пароль минимум 4 символа"})
                        over["pw"] = _hash_pw(_np)
                    # смена логина сотрудника владельцем (необязательно)
                    new_login = (body.get("new_login") or "").strip()
                    if new_login and new_login.lower() != login.lower():
                        if not _re.match(r"^[A-Za-z0-9_]{2,}$", new_login):
                            return self._send(400, {"error": "Логин: латиница, цифры, _ (от 2 символов)"})
                        if new_login.lower() in USERS_BY_LOGIN:
                            return self._send(400, {"error": "Логин «%s» уже занят" % new_login})
                        row = _emp_row(login, company=co, **over)
                        row["login"] = new_login
                        team_save(row)                                      # запись под новым логином (поля скопированы)
                        team_save(_emp_row(login, company=co, active=False))  # старый логин спрятать
                        return self._send(200, {"ok": True, "login": new_login})
                    team_save(_emp_row(login, company=co, **over))
                    return self._send(200, {"ok": True})
                elif action == "remove":
                    team_save(_emp_row(login, active=False))
                    return self._send(200, {"ok": True})
                else:
                    return self._send(400, {"error": "неизвестное действие"})
            except Exception as e:
                return self._send(500, {"error": "Не удалось сохранить: %s" % e})
        if self.path.startswith("/api/crm-data"):
            u = self._user()
            if not u:
                return self._send(401, {"error": "вход"})
            secs = u.get("sections", [])
            if not ("all" in secs or "crm" in secs or "deals" in secs or "chats" in secs or "dash" in secs):
                return self._send(403, {"error": "Нет доступа к CRM"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            data = body.get("data")
            if data is None:
                return self._send(400, {"error": "нет данных"})
            kv_save("crm_" + COMPANY_ID, data)
            return self._send(200, {"ok": True})
        if self.path.startswith("/api/account"):
            u = self._user()
            if not u:
                return self._send(401, {"error": "вход"})
            if not supa_on():
                return self._send(503, {"error": "База не настроена"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            login = (u.get("login") or "").strip()
            if not login:
                return self._send(400, {"error": "У вашего аккаунта нет логина — обратитесь к владельцу"})
            action = body.get("action")
            try:
                if action == "set_password":
                    newpw = (body.get("new_pw") or "").strip()
                    if len(newpw) < 4:
                        return self._send(400, {"error": "Пароль минимум 4 символа"})
                    team_save(_emp_row(login, pw=_hash_pw(newpw)))   # храним хешем
                    return self._send(200, {"ok": True})
                elif action == "set_login":
                    newlogin = (body.get("new_login") or "").strip()
                    if not _re.match(r"^[A-Za-z0-9_]{2,}$", newlogin):
                        return self._send(400, {"error": "Логин: латиница, цифры, _ (от 2 символов)"})
                    if newlogin.lower() != login.lower() and newlogin.lower() in USERS_BY_LOGIN:
                        return self._send(400, {"error": "Логин «%s» уже занят" % newlogin})
                    row = _emp_row(login); row["login"] = newlogin
                    team_save(row)                          # новая запись с новым логином (поля скопированы)
                    if newlogin.lower() != login.lower():
                        team_save(_emp_row(login, active=False))   # спрятать старый логин
                    return self._send(200, {"ok": True, "login": newlogin})
                elif action == "set_profile":
                    over = {}
                    if "name" in body:
                        nm = (body.get("name") or "").strip()
                        if not nm:
                            return self._send(400, {"error": "Имя не может быть пустым"})
                        over["name"] = nm
                    if "role" in body:
                        over["role"] = (body.get("role") or "").strip()
                    if "phone" in body:
                        over["phone"] = (body.get("phone") or "").strip()
                    if not over:
                        return self._send(400, {"error": "нечего сохранять"})
                    team_save(_emp_row(login, **over))
                    return self._send(200, {"ok": True, "name": over.get("name", "")})
                else:
                    return self._send(400, {"error": "неизвестное действие"})
            except Exception as e:
                return self._send(500, {"error": "Не удалось сохранить: %s" % e})
        if self.path.startswith("/api/suppliers"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            action = body.get("action")
            who = (self._user() or {}).get("name", "")   # кто вносит изменение
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                if action == "add_supplier":
                    name = (body.get("name") or "").strip()
                    if not name:
                        return self._send(400, {"error": "нужно название поставщика"})
                    _supa("POST", "suppliers", "",
                          {"company_id": _co, "name": name,
                           "note": (body.get("note") or "").strip(), "created_by": who})
                elif action == "add_txn":
                    sid = body.get("supplier_id")
                    typ = body.get("type")
                    if not sid or typ not in ("debt", "payment"):
                        return self._send(400, {"error": "нужны поставщик и тип операции"})
                    day = (body.get("date") or "").strip()
                    if not (len(day) == 10 and day[4] == "-"):
                        day = _today_str()
                    # прикреплённый чек (фото/файл) — грузим в Storage, сохраняем ссылку
                    receipt_url = ""
                    rb64 = body.get("receipt_b64") or ""
                    if rb64:
                        try:
                            if "," in rb64 and rb64[:5] == "data:":
                                rb64 = rb64.split(",", 1)[1]
                            raw = base64.b64decode(rb64)
                            if len(raw) > 10 * 1024 * 1024:
                                return self._send(200, {"ok": False, "error": "Файл больше 10 МБ — сожмите или выберите меньше"})
                            receipt_url = _supa_upload(
                                raw, body.get("receipt_type") or "application/octet-stream",
                                body.get("receipt_name") or "cheque")
                        except Exception as ue:
                            return self._send(200, {"ok": False, "error": "Не удалось загрузить чек: " + str(ue)})
                    _ins = _supa("POST", "supplier_txns", "",
                          {"company_id": _co, "supplier_id": sid, "type": typ,
                           "amount": round(_num(body.get("amount"))), "qty": _num(body.get("qty")),
                           "note": (body.get("note") or "").strip(), "date": day,
                           "receipt_url": receipt_url, "created_by": who})
                    # ВЫПЛАТА долга поставщику НЕ пишется в расходы:
                    # деньги поставщикам — это погашение долга (движение по кредиторке),
                    # а не операционный расход. Учёт ведётся только в модуле «Поставщики»
                    # (таблица supplier_txns). В expenses такие суммы не дублируем.
                elif action == "edit_supplier":      # исправить имя/телефон поставщика
                    sid = body.get("id")
                    name = (body.get("name") or "").strip()
                    if not sid or not name:
                        return self._send(400, {"error": "нужны поставщик и название"})
                    _supa("PATCH", "suppliers",
                          "?id=eq.%s&company_id=eq.%s" % (sid, _q(_co)),
                          {"name": name, "note": (body.get("note") or "").strip()})
                elif action == "edit_txn":           # исправить сумму/комментарий операции (опечатка в долге)
                    tid = body.get("id")
                    if not tid:
                        return self._send(400, {"error": "нужна операция"})
                    _eamt = round(_num(body.get("amount")))
                    _supa("PATCH", "supplier_txns",
                          "?id=eq.%s&company_id=eq.%s" % (tid, _q(_co)),
                          {"amount": _eamt,
                           "note": (body.get("note") or "").strip()})
                    # выплаты поставщикам в expenses не пишутся — синхронизировать нечего
                elif action in ("del_txn", "del_supplier"):
                    # удаление истории поставщиков отключено по решению владельца —
                    # записи защищены, удалять нельзя ни через интерфейс, ни напрямую
                    return self._send(403, {"error": "Удаление истории отключено — записи защищены"})
                else:
                    return self._send(400, {"error": "неизвестное действие"})
                return self._send(200, {"ok": True, "data": suppliers_list(_co)})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
        if self.path.startswith("/api/expenses"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            action = body.get("action")
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                if action == "add":
                    amt = round(_num(body.get("amount")))
                    if amt <= 0:
                        return self._send(400, {"error": "нужна сумма расхода"})
                    day = (body.get("date") or "").strip()
                    if not (len(day) == 10 and day[4] == "-"):
                        day = _today_str()
                    _supa("POST", "expenses", "",
                          {"company_id": _co, "amount": amt,
                           "category": (body.get("category") or "").strip(),
                           "note": (body.get("note") or "").strip(), "date": day})
                elif action == "del":
                    _supa("DELETE", "expenses",
                          "?company_id=eq.%s&id=eq.%s" % (_q(_co), _q(str(body.get("id")))))
                else:
                    return self._send(400, {"error": "неизвестное действие"})
                return self._send(200, {"ok": True, "data": expenses_view(_co)})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
        if self.path.startswith("/api/gg/products"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            action = body.get("action")
            _u = self._user() or {}
            _co = _u.get("company") or COMPANY_ID
            try:
                if action == "add":
                    name = (body.get("name") or "").strip()
                    material = (body.get("material") or "").strip()
                    category = (body.get("category") or "").strip()
                    if not name or material not in ("золото", "серебро") or not category:
                        return self._send(400, {"error": "нужны название, материал (золото/серебро) и категория"})
                    photo_url = ""
                    pb64 = body.get("photo_b64") or ""
                    if pb64:
                        try:
                            if "," in pb64 and pb64[:5] == "data:":
                                pb64 = pb64.split(",", 1)[1]
                            raw = base64.b64decode(pb64)
                            if len(raw) > 10 * 1024 * 1024:
                                return self._send(200, {"ok": False, "error": "Фото больше 10 МБ — сожмите"})
                            photo_url = _supa_upload(raw, body.get("photo_type") or "image/jpeg",
                                                      body.get("photo_name") or "product.jpg")
                        except Exception as ue:
                            return self._send(200, {"ok": False, "error": "Не удалось загрузить фото: " + str(ue)})
                    _supa("POST", "gg_products", "",
                          {"company_id": _co, "sku": _gg_next_sku(_co), "name": name,
                           "material": material, "category": category,
                           "weight_g": _num(body.get("weight_g")),
                           "purchase_price": _num(body.get("purchase_price")),
                           "qty": int(_num(body.get("qty")) or 0), "photo_url": photo_url})
                elif action == "edit":
                    pid = body.get("id")
                    if not pid:
                        return self._send(400, {"error": "нужен товар"})
                    patch = {}
                    for k in ("name", "material", "category"):
                        if body.get(k) is not None:
                            patch[k] = (body.get(k) or "").strip()
                    for k in ("weight_g", "purchase_price", "qty"):
                        if body.get(k) is not None:
                            patch[k] = _num(body.get(k))
                    pb64 = body.get("photo_b64") or ""
                    if pb64:
                        try:
                            if "," in pb64 and pb64[:5] == "data:":
                                pb64 = pb64.split(",", 1)[1]
                            raw = base64.b64decode(pb64)
                            if len(raw) <= 10 * 1024 * 1024:
                                patch["photo_url"] = _supa_upload(raw, body.get("photo_type") or "image/jpeg",
                                                                   body.get("photo_name") or "product.jpg")
                        except Exception:
                            pass
                    if patch:
                        _supa("PATCH", "gg_products",
                              "?id=eq.%s&company_id=eq.%s" % (pid, _q(_co)), patch)
                elif action == "delete":
                    pid = body.get("id")
                    if not pid:
                        return self._send(400, {"error": "нужен товар"})
                    _supa("PATCH", "gg_products",
                          "?id=eq.%s&company_id=eq.%s" % (pid, _q(_co)), {"active": False})
                else:
                    return self._send(400, {"error": "неизвестное действие"})
                return self._send(200, {"ok": True, "data": gg_products_list(_co)})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
        if self.path.startswith("/api/gg/prices"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            _u = self._user() or {}
            if not ("all" in _u.get("sections", []) or _u.get("owner")):
                return self._send(403, {"error": "Цену металла меняет только владелец"})
            _co = _u.get("company") or COMPANY_ID
            return self._send(200, {"ok": True, "data": gg_set_prices(
                _co, body.get("gold_per_g"), body.get("silver_per_g"))})
        if self.path.startswith("/api/gg/sales"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._send(400, {"error": "плохой запрос"})
            action = body.get("action")
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                if action == "sell":
                    pid = body.get("product_id")
                    qty = int(_num(body.get("qty")) or 1)
                    if not pid or qty <= 0:
                        return self._send(400, {"error": "нужны товар и количество"})
                    rows = _supa("GET", "gg_products",
                                 "?id=eq.%s&company_id=eq.%s&select=*" % (pid, _q(_co)))
                    prod = rows[0] if rows else None
                    if not prod:
                        return self._send(400, {"error": "Товар не найден"})
                    if int(prod.get("qty") or 0) < qty:
                        return self._send(400, {"error": "На складе меньше, чем указано"})
                    sale_price = _num(body.get("sale_price"))
                    if sale_price <= 0:
                        sale_price = _gg_sale_price(prod, gg_prices(_co))
                    day = (body.get("date") or "").strip()
                    if not (len(day) == 10 and day[4] == "-"):
                        day = _today_str()
                    _supa("POST", "gg_sales", "",
                          {"company_id": _co, "product_id": pid, "sku": prod.get("sku"),
                           "name": prod.get("name"), "category": prod.get("category"),
                           "qty": qty, "sale_price": sale_price,
                           "cost_price": _num(prod.get("purchase_price")), "date": day})
                    _supa("PATCH", "gg_products", "?id=eq.%s&company_id=eq.%s" % (pid, _q(_co)),
                          {"qty": int(prod.get("qty") or 0) - qty})
                else:
                    return self._send(400, {"error": "неизвестное действие"})
                return self._send(200, {"ok": True, "data": gg_sales_report(_co)})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
        if self.path.startswith("/api/dailyrep"):
            user = self._user()
            if not user:
                return self._send(401, {"error": "Требуется вход"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                body_obj = json.loads(self.rfile.read(length) or b"{}") if length else {}
            except Exception:
                return self._send(400, {"error": "неверный JSON"})
            date_ru = (body_obj.get("date") or "").strip()
            if not date_ru:
                return self._send(400, {"error": "Нет даты"})
            key = "dailyrep_%s_%s" % (COMPANY_ID, date_ru.replace(".", ""))
            kv_save(key, json.dumps(body_obj, ensure_ascii=False))
            return self._send(200, {"ok": True})
        self._send(404, {"error": "не найдено"})

    def do_GET(self):
        # Адрес без параметров: «/?v=…» (кнопка «Обновить приложение») и «/?key=…» (личная ссылка входа)
        # раньше не совпадали с "/" и отдавали 404.
        _root = self.path.split("?", 1)[0] == "/"
        # Приостановка за неоплату: кабинет не отдаём, только уведомление (см. PAY_LOCK).
        if PAY_LOCK and (_root or self.path.startswith("/index.html")):
            data = _paylock_page()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except Exception:
                pass
            return
        if PAY_LOCK and self.path.startswith("/api/"):
            return self._send(402, {"error": PAY_LOCK_MSG, "paylock": PAY_LOCK_MSG})
        if self.path.split("?", 1)[0] == "/gps.html":
            return self._gps_html_send()
        # Навигатор камер (Бишкек и трасса на Каракол): открытые данные, без входа.
        if self.path.split("?", 1)[0] in ("/kamery.html", "/kamery"):
            return self._gps_html_send("kamery.html")
        # Свой фронтенд для деплоев без отдельного статического хостинга (не-Бизмарт компании).
        if _root or self.path.startswith("/index.html"):
            raw, gz, etag = _index_html_variants()
            return self._send_page(raw, gz, etag)
        if self.path.startswith("/api/health"):
            ok = bool(CFG.get("AMO_TOKEN")) and bool(CFG.get("AMO_SUBDOMAIN"))
            return self._send(200, {"ok": ok, "account": CFG.get("AMO_SUBDOMAIN")})
        # Instagram webhook — ПУБЛИЧНЫЙ (Meta проверяет адрес). Должно отвечать сырым challenge.
        if self.path.startswith("/api/ig/webhook"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            mode = (p.get("hub.mode") or [""])[0]
            token = (p.get("hub.verify_token") or [""])[0]
            challenge = (p.get("hub.challenge") or [""])[0]
            if mode == "subscribe" and token == CFG.get("IG_VERIFY_TOKEN", ""):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain"); self.end_headers()
                self.wfile.write(challenge.encode("utf-8")); return
            self.send_response(403); self.end_headers(); return
        # WhatsApp webhook — ПУБЛИЧНЫЙ (Meta проверяет адрес). Должно отвечать сырым challenge.
        if self.path.startswith("/api/wa/webhook"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            mode = (p.get("hub.mode") or [""])[0]
            token = (p.get("hub.verify_token") or [""])[0]
            challenge = (p.get("hub.challenge") or [""])[0]
            if mode == "subscribe" and token == CFG.get("WA_VERIFY_TOKEN", ""):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain"); self.end_headers()
                self.wfile.write(challenge.encode("utf-8")); return
            self.send_response(403); self.end_headers(); return
        # Исходящее медиа Instagram — ПУБЛИЧНОЕ (Meta скачивает голосовое/файл по этой ссылке
        # без нашего логина). Доступ ограничен случайным одноразовым токеном.
        if self.path.startswith("/api/ig/outmedia"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            tok = (p.get("k") or [""])[0]
            item = _ig_outmedia.get(tok)
            if not item:
                self.send_response(404); self.end_headers(); return
            data, mime, _ts = item
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                self.wfile.write(data)
            except Exception:
                pass
            return
        if self.path.startswith("/api/auth"):
            u = self._user()
            return self._send(200 if u else 401, {"ok": bool(u),
                "name": (u or {}).get("name", ""), "sections": (u or {}).get("sections", []),
                "role": (u or {}).get("role", ""), "department": (u or {}).get("department", ""),
                "owner": bool((u or {}).get("owner")), "plan_day": (u or {}).get("plan_day", 0),
                "company": (u or {}).get("company") or COMPANY_ID})
        # Instagram OAuth — ПУБЛИЧНЫЙ (браузер открывает напрямую без заголовков авторизации)
        if self.path.startswith("/api/bizmart/ig-connect"):
            import urllib.parse as _up
            APP_ID = "3097486700451674"
            REDIRECT = "https://shturval-backend.onrender.com/api/bizmart/ig-callback"
            SCOPE = "instagram_business_basic,instagram_business_content_publish,instagram_business_manage_messages,instagram_business_manage_comments"
            auth_url = ("https://api.instagram.com/oauth/authorize?client_id=%s&redirect_uri=%s&scope=%s&response_type=code"
                        % (APP_ID, _up.quote(REDIRECT), SCOPE))
            self.send_response(302); self.send_header("Location", auth_url)
            self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers(); return
        if self.path.startswith("/api/bizmart/ig-callback"):
            import urllib.parse as _up
            qs2 = _up.parse_qs(_up.urlparse(self.path).query)
            code = (qs2.get("code") or [""])[0]
            if not code:
                err = (qs2.get("error_description") or ["нет code"])[0]
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>Ошибка: %s</h2>" % err).encode()); return
            try:
                APP_ID = "3097486700451674"
                APP_SECRET = CFG.get("IG_APP_SECRET_BIZMART_POSTING", "")
                REDIRECT = "https://shturval-backend.onrender.com/api/bizmart/ig-callback"
                data = _up.urlencode({"client_id": APP_ID, "client_secret": APP_SECRET,
                    "grant_type": "authorization_code", "redirect_uri": REDIRECT, "code": code}).encode()
                req = urllib.request.Request("https://api.instagram.com/oauth/access_token", data=data, method="POST")
                sl = json.loads(urllib.request.urlopen(req, timeout=20).read())
                sl_token = sl.get("access_token", "")
                if not sl_token:
                    raise Exception("Нет access_token: %s" % sl)
                ll_url = ("https://graph.instagram.com/access_token?grant_type=ig_exchange_token&client_secret=%s&access_token=%s"
                          % (APP_SECRET, _up.quote(sl_token)))
                ll = json.loads(urllib.request.urlopen(urllib.request.Request(ll_url, headers={"User-Agent": "Shturval/1.0"}), timeout=20).read())
                ll_token = ll.get("access_token", "")
                if not ll_token:
                    raise Exception("Нет долгого токена: %s" % ll)
                ig_id, username = ig_resolve(ll_token)
                if not ig_id:
                    raise Exception("Не удалось получить ig_id")
                _supa("POST", "ig_accounts", "?on_conflict=company_id,ig_id",
                      {"company_id": COMPANY_ID, "ig_id": ig_id, "username": username, "token": ll_token})
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>✅ Готово!</h2><p>@%s подключён. Токен сохранён. Можно закрыть страницу.</p>" % username).encode())
                print("[ig-callback] Токен @%s (%s) сохранён" % (username, ig_id))
            except urllib.error.HTTPError as e:
                body = ""
                try: body = e.read().decode()[:800]
                except Exception: pass
                print("[ig-callback] HTTP %s от Meta: %s" % (e.code, body))
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>Ошибка Meta (HTTP %s)</h2><pre>%s</pre>" % (e.code, body)).encode())
            except Exception as e:
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>Ошибка</h2><pre>%s</pre>" % str(e)).encode())
            return
        if self.path.startswith("/api/gps/"):
            return self._gps_get()       # проверяет вход сам: кроме логина принимает личную ссылку
        # всё остальное под /api/ — нужен вход и доступ к разделу
        if self.path.startswith("/api/"):
            u = self._user()
            if not u:
                return self._send(401, {"error": "Требуется вход"})
            if not _allowed(u, self.path):
                return self._send(403, {"error": "Нет доступа к этому разделу"})
            _REQ.company = u.get("company") or COMPANY_ID
            _REQ.rent_branch = ""        # сбрасываем на каждом запросе: поток переиспользуется
        if self.path.startswith("/api/bot-feedback"):
            return self._send(200, {"fixes": BOT_FEEDBACK, "total": len(BOT_FEEDBACK)})
        if self.path.startswith("/api/payroll"):
            u = self._user()
            if not u:
                return self._send(401, {"error": "вход"})
            secs = u.get("sections", [])
            co = u.get("company") or COMPANY_ID
            if "all" in secs or "hr" in secs:      # владелец и HR-менеджер видят всех СВОЕЙ компании
                mon = None
                try:
                    q = urllib.parse.urlparse(self.path).query
                    mv = urllib.parse.parse_qs(q).get("month", [""])[0]
                    if re.match(r"^\d{4}-\d{2}$", mv or ""):
                        mon = mv
                except Exception:
                    mon = None
                return self._send(200, {"all": payroll_all(co, mon), "month": mon or _cur_month()})
            _cm, _pf, _dp = rent_commissions(co)
            _c = _cm.get((u.get("name") or "").strip(), 0) or _cm.get((u.get("login") or "").strip(), 0)
            _cp = _pf.get((u.get("name") or "").strip(), _pf.get((u.get("login") or "").strip(), _dp))
            return self._send(200, {"me": payroll_view(u, None, _c, _cp, rent_fx(co))})
        if self.path.startswith("/api/deptplan"):
            u = self._user(); secs = u.get("sections", []) if u else []
            if not (u and ("all" in secs or "hr" in secs)):   # планы отделов — владелец и HR
                return self._send(403, {"error": "Только владелец или HR"})
            return self._send(200, {"departments": dept_plan_all(u.get("company") or COMPANY_ID)})
        if self.path.startswith("/api/crm-data"):
            u = self._user()
            if not u:
                return self._send(401, {"error": "вход"})
            secs = u.get("sections", [])
            if not ("all" in secs or "crm" in secs or "deals" in secs or "chats" in secs or "dash" in secs):
                return self._send(403, {"error": "Нет доступа к CRM"})
            return self._send(200, {"data": kv_load("crm_" + COMPANY_ID)})
        if self.path.startswith("/api/amo-import"):
            u = self._user(); secs = u.get("sections", []) if u else []
            if not (u and ("all" in secs or "crm" in secs or "deals" in secs)):
                return self._send(403, {"error": "Импорт может делать владелец или менеджер CRM"})
            try:
                return self._send(200, amo_import())
            except Exception as e:
                return self._send(500, {"error": "Импорт не удался: %s" % e})
        if self.path.startswith("/api/staff"):
            u = self._user()
            if not (u and "all" in u.get("sections", [])):
                return self._send(403, {"error": "Только владелец видит персонал"})
            staff = [{"name": v.get("name", ""), "login": v.get("login", ""),
                      "sections": v.get("sections", []),
                      "role": v.get("role", ""), "department": v.get("department", ""),
                      "plan_day": v.get("plan_day", 0)}
                     for v in company_users(u.get("company") or COMPANY_ID) if "all" not in v.get("sections", []) and not v.get("owner")]
            return self._send(200, {"staff": staff, "total": len(staff)})
        if self.path.startswith("/api/rent"):
            # доступ уже проверен общим шлюзом выше (раздел "rent")
            from urllib.parse import urlparse, parse_qs
            _q = parse_qs(urlparse(self.path).query)
            per = (_q.get("period", [""])[0] or "").strip()
            _REQ.rent_branch = (_q.get("br", [""])[0] or "").strip()   # какой прокат открыт
            _co = (self._user() or {}).get("company") or COMPANY_ID
            return self._send(200, rent_build(per or None, _co))
        if self.path.startswith("/api/track"):
            # GPS-пробег автопарка (Wialon). Считается в фоне, отдаётся из кэша.
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            per = (q.get("period", [""])[0] or "").strip()
            _REQ.rent_branch = (q.get("br", [""])[0] or "").strip()    # какой прокат открыт
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                iv = int(q.get("interval", [None])[0] or rent_doc(_co).get("oil_interval") or 5000)
            except Exception:
                iv = 5000
            return self._send(200, track_get(_co, per, max(1000, min(30000, iv))))
        if self.path.startswith("/api/gg/products"):
            from urllib.parse import urlparse, parse_qs
            q = (parse_qs(urlparse(self.path).query).get("q", [""])[0] or "").strip()
            _co = (self._user() or {}).get("company") or COMPANY_ID
            return self._send(200, gg_products_list(_co, q))
        if self.path.startswith("/api/gg/prices"):
            _co = (self._user() or {}).get("company") or COMPANY_ID
            return self._send(200, gg_prices(_co))
        if self.path.startswith("/api/gg/sales"):
            from urllib.parse import urlparse, parse_qs
            per = (parse_qs(urlparse(self.path).query).get("period", [""])[0] or "").strip()
            _co = (self._user() or {}).get("company") or COMPANY_ID
            return self._send(200, gg_sales_report(_co, per or None))
        if self.path.startswith("/api/gg/analytics"):
            _co = (self._user() or {}).get("company") or COMPANY_ID
            return self._send(200, gg_analytics(_co))
        if self.path.startswith("/api/overview"):
            return self._send(200, get_overview())
        if self.path.startswith("/api/categories"):
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                return self._send(200, build_categories(_co))
            except Exception as e:
                return self._send(200, {"categories": [], "error": str(e)})
        if self.path.startswith("/api/inventory"):
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                return self._send(200, get_inventory(_co))
            except Exception as e:
                src = "1С" if _co == BIZMART_ID else "Wildberries"
                return self._send(200, {"error": "Нет связи с %s: %s" % (src, e)})
        if self.path.startswith("/api/dailyrep"):
            from urllib.parse import urlparse, parse_qs
            user = self._user()
            if not user:
                return self._send(401, {"error": "Требуется вход"})
            qs2 = parse_qs(urlparse(self.path).query)
            date_ru = qs2.get("date", [""])[0].strip()
            key = "dailyrep_%s_%s" % (COMPANY_ID, date_ru.replace(".", ""))
            val = kv_load(key)
            if val and isinstance(val, str):
                try:
                    val = json.loads(val)
                except Exception:
                    val = None
            val = val or {}
            try:
                auto = rpt_auto_data_for_date(date_ru)
            except Exception:
                auto = {"pay": {}, "loss_items": []}
            # auto_pay — реальные суммы по способам оплаты из 1С, нужны ТОЛЬКО для сверки
            # написанного кассиром с фактом. Кассирам не отдаём — иначе подправят цифры под
            # факт и проверка расхождений потеряет смысл. Как и «Контроль потерь» (себестоимость).
            _is_owner = "all" in (user.get("sections") or [])
            val["auto_pay"] = auto.get("pay", {}) if _is_owner else {}
            val["loss_items"] = auto.get("loss_items", []) if _is_owner else []
            return self._send(200, val)
        if self.path.startswith("/api/assortment"):
            from urllib.parse import urlparse, parse_qs
            _co = (self._user() or {}).get("company") or COMPANY_ID
            _q = parse_qs(urlparse(self.path).query)
            _rf = (_q.get("from", [""])[0] or "").strip()
            _rt = (_q.get("to", [""])[0] or "").strip()
            try:
                days = int(_q.get("days", ["30"])[0])
            except ValueError:
                days = 30
            if _co != BIZMART_ID:
                # Wildberries отключён: у этой компании нет источника данных.
                return self._send(200, {"error": "Источник данных не подключён"})
            # part=dept — только «средний чек по отделам» для дашборда (~1 КБ вместо 0,7–1,2 МБ
            # полного отчёта). Без параметра — как раньше (копии фронта других компаний).
            _part = (_q.get("part", [""])[0] or "").strip()
            try:
                if _rf and _rt:   # произвольный период с календаря
                    _res = get_assortment_range(_rf, _rt)
                else:
                    _res = get_assortment(days)
                if _part == "dept" and isinstance(_res, dict):
                    _res = {k: _res[k] for k in _ASSORT_DEPT_KEYS if k in _res}
                return self._send(200, _res)
            except Exception as e:
                return self._send(200, {"error": "Нет связи с 1С: " + str(e), "groups": []})
        if self.path.startswith("/api/forecast"):
            _co = (self._user() or {}).get("company") or COMPANY_ID
            if _co != BIZMART_ID:
                return self._send(200, {"error": "Прогноз считается только по данным 1С."})
            try:
                return self._send(200, build_forecast())
            except Exception as e:
                return self._send(200, {"error": "Не удалось посчитать прогноз: " + str(e)})
        if self.path.startswith("/api/sales-history"):
            from urllib.parse import urlparse, parse_qs
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                days = int(parse_qs(urlparse(self.path).query).get("days", ["14"])[0])
            except ValueError:
                days = 14
            if _co != BIZMART_ID:
                # Wildberries отключён: у этой компании нет источника данных.
                return self._send(200, {"error": "Источник данных не подключён"})
            return self._send(200, sales_history(max(1, min(days, 400))))
        if self.path.startswith("/api/sales"):
            from urllib.parse import urlparse, parse_qs
            _co = (self._user() or {}).get("company") or COMPANY_ID
            date = (parse_qs(urlparse(self.path).query).get("date", [""])[0] or "").strip()
            if _co != BIZMART_ID:
                # Wildberries отключён: у этой компании нет источника данных.
                return self._send(200, {"error": "Источник данных не подключён"})
            try:
                return self._send(200, sales_day(date))
            except Exception as e:
                return self._send(200, {"error": "Нет связи с 1С: " + str(e), "receipts": []})
        if self.path.startswith("/api/market"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            try:
                return self._send(200, market_search(q))
            except Exception as e:
                return self._send(200, {"items": [], "error": str(e)})
        if self.path.startswith("/api/wbads"):
            # Заглушка: Wildberries убран, маршрут оставлен ради старого фронта.
            return self._send(200, {"has_token": False, "groups": [], "active": 0, "total": 0})
        if self.path.startswith("/api/wborders"):
            # Заглушка: Wildberries убран, но маршрут оставлен, чтобы старый
            # фронт получал нули, а не 404.
            return self._send(200, {"today": {}, "week": {}, "month": {}})
        if self.path.startswith("/api/wbfinance"):
            from urllib.parse import urlparse, parse_qs
            _co = (self._user() or {}).get("company") or COMPANY_ID
            if _co == BIZMART_ID:
                return self._send(200, {"period_days": 30, "retail_amount": 0, "commission": 0,
                                         "logistics": 0, "storage": 0, "penalty": 0, "payout": 0})
            try:
                days = int(parse_qs(urlparse(self.path).query).get("days", ["14"])[0])
            except ValueError:
                days = 14
            return self._send(200, {"period_days": days, "retail_amount": 0, "commission": 0,
                                     "logistics": 0, "storage": 0, "penalty": 0, "payout": 0})
        if self.path.startswith("/api/_mem"):
            # Диагностика расхода памяти: сколько занимает процесс и что держат кэши.
            _u = self._user()
            if not (_u and "all" in _u.get("sections", [])):
                return self._send(403, {"error": "Только владелец"})
            if "clear=1" in self.path:
                # Сброс кэшей без перезапуска: фото/голосовые перекачаются и
                # перекодируются при следующем открытии переписки, отчёты — из Supabase.
                _freed = (sum(_blob_len(v) for v in _ig_outmedia.values())
                          + sum(_blob_len(v) for v in _audio_mp3_cache.values()))
                _ig_outmedia.clear(); _audio_mp3_cache.clear()
                for _st in list(_assort_cache.values()) + list(_assort_range_cache.values()):
                    if not _st.get("refreshing"):
                        _freed += _blob_len(_st.get("data")); _st["data"] = None
                _mem_release()
                return self._send(200, {"cleared_mb": round(_freed / 1048576.0, 1),
                                        "rss_mb": _mem_rss_mb()})
            def _sz(c):
                try:
                    return round(sum(_blob_len(v) for v in c.values()) / 1048576.0, 1)
                except Exception:
                    return 0.0
            _snap = 0
            for _st in list(_assort_cache.values()) + list(_assort_range_cache.values()):
                _snap += _blob_len(_st.get("data"))
            return self._send(200, {
                "rss_mb": _mem_rss_mb(),
                "ig_outmedia_mb": _sz(_ig_outmedia), "ig_outmedia_n": len(_ig_outmedia),
                "audio_mp3_mb": _sz(_audio_mp3_cache), "audio_mp3_n": len(_audio_mp3_cache),
                "assort_snapshots_mb": round(_snap / 1048576.0, 1),
                "assort_periods": len(_assort_cache), "assort_ranges": len(_assort_range_cache),
                "rent_docs": len(_RENT_DOC_CACHE),
                "rent_docs_mb": round(_deep_size(_RENT_DOC_CACHE) / 1048576.0, 1),
                "rent_build_n": len(_RENT_BUILD_CACHE),
                "rent_build_mb": round(_deep_size(_RENT_BUILD_CACHE) / 1048576.0, 1),
                "goods_n": len(_goods.get("goods") or []),
                "goods_mb": round(_deep_size(_goods.get("goods")) / 1048576.0, 1),
                "cache_top_mb": sorted(((k, round(_deep_size(v) / 1048576.0, 1)) for k, v in list(_cache.items())),
                                       key=lambda kv: -kv[1])[:8],
                "threads": threading.active_count(),
            })
        if self.path.startswith("/api/ads/"):
            from urllib.parse import urlparse, parse_qs
            _qp = parse_qs(urlparse(self.path).query)
            q = (_qp.get("q", [""])[0] or "").strip()
            _per = (_qp.get("period", [""])[0] or "").strip()
            _since = (_qp.get("since", [""])[0] or "").strip()
            _until = (_qp.get("until", [""])[0] or "").strip()
            _camp = (_qp.get("campaign", [""])[0] or "").strip()
            try:
                if self.path.startswith("/api/ads/status"):
                    return self._send(200, ads_status())
                if self.path.startswith("/api/ads/campaigns"):
                    return self._send(200, ads_campaigns())
                if self.path.startswith("/api/ads/report"):
                    return self._send(200, ads_report(_per, _since, _until))
                if self.path.startswith("/api/ads/analysis"):
                    return self._send(200, ads_analysis(_camp, _per, _since, _until))
                if self.path.startswith("/api/ads/interests"):
                    return self._send(200, ads_search_interests(q))
                if self.path.startswith("/api/ads/geo"):
                    return self._send(200, ads_search_geo(q))
                if self.path.startswith("/api/ads/locales"):
                    return self._send(200, ads_search_locales(q))
                if self.path.startswith("/api/ads/behaviors"):
                    return self._send(200, ads_search_behaviors(q))
                if self.path.startswith("/api/ads/suggest"):
                    return self._send(200, ads_suggest_interests([n for n in q.split("||") if n.strip()]))
                if self.path.startswith("/api/ads/posts"):
                    return self._send(200, ads_list_posts())
            except Exception as e:
                return self._send(200, {"error": str(e)})
            return self._send(404, {"error": "неизвестный метод рекламы"})
        if self.path.startswith("/api/suppliers"):
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                return self._send(200, suppliers_list(_co))
            except Exception as e:
                return self._send(200, {"suppliers": [], "total_debt": 0, "error": str(e)})
        if self.path.startswith("/api/expenses"):
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                return self._send(200, expenses_view(_co))
            except Exception as e:
                return self._send(200, {"expenses": [], "error": str(e)})
        if self.path.startswith("/api/products"):
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query)
            q = qs.get("q", [""])[0]
            cat = qs.get("cat", [""])[0]
            scat = qs.get("scat", [""])[0]
            in_stock = qs.get("in_stock", ["0"])[0] in ("1", "true", "yes")
            try:
                page = int(qs.get("page", ["1"])[0])
            except ValueError:
                page = 1
            _co = (self._user() or {}).get("company") or COMPANY_ID
            try:
                return self._send(200, search_products(q, max(1, page), cat=cat, in_stock=in_stock,
                                                        scat=scat, company=_co))
            except Exception as e:
                src = "1С" if _co == BIZMART_ID else "Wildberries"
                return self._send(200, {"error": "Нет связи с %s: %s" % (src, e), "items": [], "total": 0})
        if self.path.startswith("/api/ig/clients"):
            try:
                return self._send(200, {"clients": ig_clients_base()})
            except Exception as e:
                return self._send(200, {"clients": [], "error": str(e)})
        if self.path.startswith("/api/wa/clients"):
            try:
                return self._send(200, {"clients": wa_clients_base()})
            except Exception as e:
                return self._send(200, {"clients": [], "error": str(e)})
        if self.path.startswith("/api/ig/conversations"):
            try:
                return self._send(200, {"conversations": ig_conversations(),
                                        "accounts": [{"username": a.get("username"), "ig_id": a.get("ig_id")}
                                                     for a in _my_ig_accounts()]})
            except Exception as e:
                return self._send(200, {"conversations": [], "error": str(e)})
        if self.path.startswith("/api/ig/thread"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            acc = (p.get("account") or [""])[0]; cust = (p.get("customer") or [""])[0]
            if not acc or not cust:
                return self._send(400, {"error": "нужны account и customer"})
            try:
                return self._send(200, ig_thread(acc, cust))
            except Exception as e:
                return self._send(200, {"msgs": [], "error": str(e)})
        if self.path.startswith("/api/ig/broadcast"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            account = (p.get("account") or ["all"])[0]
            try:
                return self._send(200, ig_broadcast_count(account))
            except Exception as e:
                return self._send(200, {"eligible": 0, "error": str(e)})
        if self.path.startswith("/api/wa/broadcast"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            account = (p.get("account") or ["all"])[0]
            try:
                days = int((p.get("days") or ["0"])[0])
            except Exception:
                days = 0
            try:
                return self._send(200, wa_broadcast_count(account, max(0, days)))
            except Exception as e:
                return self._send(200, {"eligible": 0, "total": 0, "error": str(e)})
        if self.path.startswith("/api/ig/accounts"):
            return self._send(200, {"accounts": [{"username": a.get("username"), "ig_id": a.get("ig_id")}
                                                 for a in _my_ig_accounts()]})
        if self.path.startswith("/api/wa/conversations"):
            try:
                return self._send(200, {"conversations": wa_conversations(),
                                        "accounts": [{"display": a.get("display"), "phone_id": a.get("phone_id")}
                                                     for a in _my_wa_accounts()]})
            except Exception as e:
                return self._send(200, {"conversations": [], "error": str(e)})
        if self.path.startswith("/api/wa/thread"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            acc = (p.get("account") or [""])[0]; cust = (p.get("customer") or [""])[0]
            if not acc or not cust:
                return self._send(400, {"error": "нужны account и customer"})
            try:
                return self._send(200, wa_thread(acc, cust))
            except Exception as e:
                return self._send(200, {"msgs": [], "error": str(e)})
        if self.path.startswith("/api/tg/conversations"):
            try:
                return self._send(200, {"conversations": tg_conversations(),
                                        "accounts": [{"display": _tg_acct()}] if tg_on() else []})
            except Exception as e:
                return self._send(200, {"conversations": [], "error": str(e)})
        if self.path.startswith("/api/tg/thread"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            acc = (p.get("account") or [""])[0]; cust = (p.get("customer") or [""])[0]
            if not cust:
                return self._send(400, {"error": "нужен customer"})
            try:
                return self._send(200, tg_thread(acc or _tg_acct(), cust))
            except Exception as e:
                return self._send(200, {"msgs": [], "error": str(e)})
        if self.path.startswith("/api/tg/clients"):
            try:
                return self._send(200, {"clients": tg_clients_base()})
            except Exception as e:
                return self._send(200, {"clients": [], "error": str(e)})
        if self.path.startswith("/api/wa/media"):
            # Прокси: скачиваем медиа из Meta (нужен токен) и отдаём браузеру для показа/прослушивания.
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            mid = (p.get("id") or [""])[0]; phone = (p.get("phone") or [""])[0]
            if not mid:
                return self._send(400, {"error": "нужен id медиа"})
            if phone and not _wa_account_owned(phone):
                return self._send(403, {"error": "Этот номер WhatsApp вам не принадлежит"})
            try:
                data, mime = wa_media_download(mid, phone)
            except Exception as e:
                return self._send(200, {"error": "медиа недоступно: " + str(e)})
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=86400")
            # CORS — фронт на другом домене (Vercel) тянет медиа через fetch; без этого браузер блокирует ответ.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
            self.end_headers()
            try:
                self.wfile.write(data)
            except Exception:
                pass
            return
        if self.path.startswith("/api/ig/media"):
            # Прокси входящих вложений Instagram: сервер скачивает CDN-ссылку и отдаёт браузеру
            # (у клиента прямая ссылка не открывается — CORS/срок). u = сама CDN-ссылка.
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            u = (p.get("u") or [""])[0]; acc = (p.get("account") or [""])[0]
            if not u:
                return self._send(400, {"error": "нужна ссылка медиа"})
            if acc and not _ig_account_owned(acc):
                return self._send(403, {"error": "Этот аккаунт Instagram вам не принадлежит"})
            try:
                data, mime = ig_media_download(u, acc)
            except Exception as e:
                return self._send(200, {"error": "медиа недоступно: " + str(e)})
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=86400")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
            self.end_headers()
            try:
                self.wfile.write(data)
            except Exception:
                pass
            return
        if self.path.startswith("/api/wa/profile"):
            p = _parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            phone = (p.get("phone") or [""])[0]
            try:
                return self._send(200, wa_business_profile(phone))
            except Exception as e:
                return self._send(200, {"error": str(e)})
        if self.path.startswith("/api/wa/accounts"):
            return self._send(200, {"accounts": [{"display": a.get("display"), "phone_id": a.get("phone_id")}
                                                 for a in _my_wa_accounts()]})
        if self.path.startswith("/api/ig/bot"):
            return self._send(200, {"settings": _igbot_get(),
                                    "has_key": bool(CFG.get("ANTHROPIC_API_KEY")),
                                    "default_prompt": IGBOT_DEFAULT_PROMPT,
                                    "stats": kv_load("igbot_stats") or {},
                                    "errors": kv_load("igbot_errors") or []})
        if self.path.startswith("/api/bizmart/queue"):
            if not supa_on():
                return self._send(503, {"error": "Supabase не настроен"})
            try:
                rows = _supa("GET", "bizmart_post_queue",
                             "?order=scheduled_at.asc&limit=100&select=id,scheduled_at,media_type,media_url,cover_url,caption,ig_account_id,tg_channel,status,error,created_at,published_at")
                return self._send(200, {"queue": rows or []})
            except Exception as e:
                return self._send(500, {"error": str(e)})
        if self.path.startswith("/api/bizmart/ig-health"):
            # Живая проверка всех токенов Instagram. ?refresh=0 — только проверить, не продлевать.
            if not supa_on():
                return self._send(503, {"error": "Supabase не настроен"})
            try:
                from urllib.parse import urlparse as _up2, parse_qs as _pq2
                qs = _pq2(_up2(self.path).query)
                do_refresh = (qs.get("refresh") or ["1"])[0] != "0"
                res = ig_tokens_health(refresh=do_refresh)
                return self._send(200, {"accounts": res,
                                        "alive": sum(1 for r in res if r["alive"]),
                                        "dead": [r["username"] for r in res if not r["alive"]],
                                        "checked_at": _ig_now_iso()})
            except Exception as e:
                return self._send(500, {"error": str(e)})
        if self.path.startswith("/api/bizmart/ig-connect"):
            APP_ID = "3097486700451674"
            REDIRECT = "https://shturval-backend.onrender.com/api/bizmart/ig-callback"
            SCOPE = "instagram_business_basic,instagram_business_content_publish,instagram_business_manage_messages,instagram_business_manage_comments"
            import urllib.parse as _up
            auth_url = ("https://api.instagram.com/oauth/authorize?client_id=%s&redirect_uri=%s&scope=%s&response_type=code"
                        % (APP_ID, _up.quote(REDIRECT), SCOPE))
            self.send_response(302); self.send_header("Location", auth_url)
            self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers(); return
        if self.path.startswith("/api/bizmart/ig-callback"):
            import urllib.parse as _up
            qs2 = _up.parse_qs(_up.urlparse(self.path).query)
            code = (qs2.get("code") or [""])[0]
            if not code:
                err = (qs2.get("error_description") or ["нет code"])[0]
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>Ошибка: %s</h2>" % err).encode()); return
            try:
                APP_ID = "3097486700451674"
                APP_SECRET = CFG.get("IG_APP_SECRET_BIZMART_POSTING", "")
                REDIRECT = "https://shturval-backend.onrender.com/api/bizmart/ig-callback"
                data = _up.urlencode({"client_id": APP_ID, "client_secret": APP_SECRET,
                    "grant_type": "authorization_code", "redirect_uri": REDIRECT, "code": code}).encode()
                req = urllib.request.Request("https://api.instagram.com/oauth/access_token", data=data, method="POST")
                sl = json.loads(urllib.request.urlopen(req, timeout=20).read())
                sl_token = sl.get("access_token", "")
                if not sl_token:
                    raise Exception("Нет access_token: %s" % sl)
                ll_url = ("https://graph.instagram.com/access_token?grant_type=ig_exchange_token&client_secret=%s&access_token=%s"
                          % (APP_SECRET, _up.quote(sl_token)))
                ll = json.loads(urllib.request.urlopen(urllib.request.Request(ll_url, headers={"User-Agent": "Shturval/1.0"}), timeout=20).read())
                ll_token = ll.get("access_token", "")
                if not ll_token:
                    raise Exception("Нет долгого токена: %s" % ll)
                ig_id, username = ig_resolve(ll_token)
                if not ig_id:
                    raise Exception("Не удалось получить ig_id")
                _supa("POST", "ig_accounts", "?on_conflict=company_id,ig_id",
                      {"company_id": COMPANY_ID, "ig_id": ig_id, "username": username, "token": ll_token})
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>✅ Готово!</h2><p>@%s подключён. Токен сохранён. Можно закрыть страницу.</p>" % username).encode())
                print("[ig-callback] Токен @%s (%s) сохранён" % (username, ig_id))
            except urllib.error.HTTPError as e:
                body = ""
                try: body = e.read().decode()[:800]
                except Exception: pass
                print("[ig-callback] HTTP %s от Meta: %s" % (e.code, body))
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>Ошибка Meta (HTTP %s)</h2><pre>%s</pre>" % (e.code, body)).encode())
            except Exception as e:
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                self.wfile.write(("<h2>Ошибка</h2><pre>%s</pre>" % str(e)).encode())
            return
        if self.path.startswith("/api/chats"):
            if CFG.get("CHATPLACE_KEY"):
                try:
                    return self._send(200, cached("chats", 30, build_chats))
                except Exception as e:
                    return self._send(200, {"chats": [], "total": 0, "error": "ChatPlace: " + str(e)})
            p = os.path.join(HERE, "chats-data.json")
            data = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"chats": []}
            return self._send(200, data)
        if self.path.startswith("/api/chat"):
            from urllib.parse import urlparse, parse_qs
            cid = parse_qs(urlparse(self.path).query).get("id", [""])[0]
            if not cid:
                return self._send(400, {"error": "нет id"})
            try:
                return self._send(200, build_chat_messages(cid))
            except Exception as e:
                return self._send(200, {"msgs": [], "error": "ChatPlace: " + str(e)})
        self._send(404, {"error": "не найдено"})

    def log_message(self, *a):
        pass  # тихий режим

if __name__ == "__main__":
    if not CFG.get("AMO_TOKEN"):
        print("⚠️  Токен не найден. Проверь файл backend/secret.env")
    print("=" * 48)
    print("  ШТУРВАЛ — сервер-посредник запущен ✅")
    print("  Аккаунт amoCRM:", CFG.get("AMO_SUBDOMAIN"))
    print("  Адрес: http://localhost:{}".format(PORT))
    print("  Чтобы остановить — закрой это окно или нажми Ctrl+C")
    print("=" * 48)
    reload_users()   # подхватить сотрудников из базы (таблица employees)
    # фоновый прогрев каталога 1С и сводки amoCRM (чтобы запросы отвечали мгновенно)
    if CFG.get("YAROS_URL") or CFG.get("AMO_TOKEN"):
        threading.Thread(target=_warmer, daemon=True).start()
    # фоновый анализ чатов → авто-раскладка по воронке
    if CFG.get("CHATPLACE_KEY"):
        threading.Thread(target=_chat_analyzer, daemon=True).start()
    # авто-обучение ИИ-бота по расписанию
    if CFG.get("ANTHROPIC_API_KEY"):
        threading.Thread(target=_igbot_scheduler, daemon=True).start()
    # Bizmart автопостинг — публикует из очереди по расписанию
    if CFG.get("IG_TOKEN_BIZMART_KG") and supa_on():
        threading.Thread(target=_biz_post_scheduler, daemon=True).start()
        print("  Bizmart автопостинг: активен ✅")
    # Сторож токенов Instagram — продлевает заранее и сообщает о слетевших
    if supa_on():
        threading.Thread(target=_ig_tokens_watchdog, daemon=True).start()
        print("  Сторож токенов Instagram: активен ✅ (проверка раз в %s ч, продление за %s дн.)"
              % (IG_TOKEN_CHECK_HOURS, 60 - IG_TOKEN_REFRESH_DAYS))
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
