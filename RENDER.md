# Render orqali COFFEEUP backend

`render.yaml` bitta pullik Docker web service va alohida PostgreSQL 18 yaratadi. Web service ichida API va Telegram polling alohida jarayonlarda ishlaydi. Ular bir xil doimiy diskni ishlatadi: `/var/data/coffeeup/files`. Shu sabab API yuklagan rasm/QR botga, bot yuklagan chek esa API operatoriga ko'rinadi. Bitta service instance ishlatiladi.

Tanlangan web reja `1c-2g`, DB reja `0.1c-256mb`, doimiy disk 5 GB. Render yaratish oynasida amaldagi narxni ko'rsatadi. Ushbu Blueprint bepul tarif uchun emas. Mahalliy fayllar va PostgreSQL bazasi Render'ga avtomatik ko'chirilmaydi.

## Deploy

### Startup fix and exact Render environment

Keep **Root Directory empty**, **Dockerfile Path `./Dockerfile.render`**, Docker
command unset (use the image CMD), and health check **`/ready`**. The service and
database must be in the **same Render account and region (`frankfurt`)**. Keep the
database external IP allowlist empty; internal connections do not require public
database access. Do not replace the existing database or reset its credentials.

Set these values on the existing web service (Blueprint applies them for a new service):

| Key | Exact value / source |
|---|---|
| `ENVIRONMENT` | `production` |
| `TZ` | `Asia/Tashkent` |
| `COOKIE_SECURE` | `true` |
| `HOME` | `/home/coffeeup` (also enforced by the launcher for UID 10001) |
| `PGSSLMODE` | `require` (TLS; no plaintext fallback) |
| `STORAGE_PATH` | `/var/data/coffeeup/files` |
| `MIGRATION_DATABASE_URL` | The **Internal Database URL** from the existing `coffeeup-db` Info page, using its original owner login; Blueprint `fromDatabase: coffeeup-db / connectionString` |
| `APP_DATABASE_PASSWORD` | Preserve the existing Render-generated secret, at least 24 characters; Blueprint `generateValue: true` |
| `BOOTSTRAP_ADMIN_LOGIN` | `admin` |
| `BOOTSTRAP_ADMIN_PASSWORD` | Preserve the configured secret, 12–128 characters |
| `BOT_ENABLED` | `true` with the existing valid `BOT_TOKEN`; use `false` if intentionally running API only |
| `BOT_TOKEN` | Existing BotFather secret when the bot is enabled |
| `ALLOWED_ORIGINS` | `[]` for API/Swagger only, or a JSON list containing your existing HTTPS frontend origin |
| `PUBLIC_FRONTEND_URL` | Empty for API only, or the existing frontend HTTPS URL |
| `SEED_REAL_CATALOG` | `true` preserves the current idempotent catalog seeding behavior |
| `DATABASE_URL` | Do not enter an owner URL here; the launcher derives the restricted `coffeeup_app` URL |
| `PORT` | Render-provided; leave unset (launcher default `10000`) |

The native `https://<service-name>.onrender.com` URL works for `/health`, `/ready`
and `/docs`; a custom domain is not required. No frontend change is needed for
this startup fix. If the DB URL already contains `sslmode` or `ssl`, use `require`
for Render internal TLS. URL query options override `PGSSLMODE`; do not use
`disable`, `allow`, or `prefer`. Render internal certificates are self-signed, so
`verify-ca` / `verify-full` are not supported for this connection.

After deploying the fixed commit, use Render **Shell** for a read-only check:

```sh
python -m app.hosting cli provision-db --check-only
```

This connects as the migration owner to verify database/schema ownership,
`CREATEROLE`, schema `USAGE` and `CREATE`, then connects separately as
`coffeeup_app` to verify login and runtime/table privileges. It performs SELECTs
only, does not change passwords or grants, and logs no URL, host, password, SQL
statement, parameters, or raw exception message. Every owner check and runtime
check should be `True`; after migrations `tables` should be nonzero and
`permissions_ok=True`. A successful owner connection verifies DNS/TCP/TLS/auth
from the service to the configured database. Confirm the URL is the **Internal**
URL in Render to establish that this is private-network connectivity.

Interpret failures by `stage`, `category`, `exception`, `errno`, and `sqlstate`:

- `owner-connect`, `local-filesystem`, `PermissionError`, `errno=13`, no SQLSTATE:
  a local file lookup failed before PostgreSQL executed SQL. The old launcher
  could preserve `HOME=/root` after dropping UID, causing asyncpg's TLS file
  probes to fail. The image and launcher now set `/home/coffeeup`.
- `owner-connect`, `os-permission` with no SQLSTATE: an OS/socket permission
  failure; check platform networking. Do not change PostgreSQL GRANTs for this.
- `network-or-os`: DNS, TCP refusal/timeout, TLS or another OS connection failure;
  verify account, region, Internal Database URL and TLS options.
- `postgresql-permission`, SQLSTATE `42501`: PostgreSQL rejected a SQL operation;
  the stage identifies owner inspection, role alteration or a grant. Use the
  original database owner with `CREATEROLE` and public-schema ownership. For an
  existing role, PostgreSQL 16+ also requires its owner to have `ADMIN OPTION`.
  If that was lost, have the database administrator repair the owner access;
  never grant those privileges to `coffeeup_app`.
- SQLSTATE `42704`: undefined database object/role. The previous
  `has_schema_privilege('PUBLIC', ...)` call incorrectly treated `PUBLIC` as a
  named role. Provisioning now revokes the public-schema CREATE grant directly.
- `configuration-or-client`: settings or a failed security precondition. Check
  the preceding boolean owner/runtime checks. Elevated runtime roles or runtime
  role memberships are rejected, not silently accepted.

New roles use PostgreSQL's non-superuser/non-replication/non-BYPASSRLS defaults
and explicit `NOCREATEDB NOCREATEROLE`. Existing roles are checked for elevated
attributes and memberships before only LOGIN/password are updated. This avoids
managed-owner failures caused by repeating `ALTER ROLE ... NOSUPERUSER ...
NOREPLICATION`. Table grants, append-only history restrictions, migrations,
bootstrap and real-catalog seeding remain in the startup sequence. API, bot and
seed commands use `coffeeup_app`; the API and bot never receive owner
credentials. Never run the API or bot using the owner URL.

Verified locally on an isolated PostgreSQL 18 cluster with a non-superuser
`CREATEROLE` database owner: initial provisioning before migrations, migration
upgrade, repeated provisioning, read-only verification, runtime DDL/role-creation
denials, and existing hosting/seeder/catalog regressions. Live Render network
and owner state must be confirmed by the above check on the deployed service;
local tests cannot establish that private-network state.

References: [Render connections and internal TLS](https://render.com/docs/postgresql-creating-connecting),
[PostgreSQL 18 ALTER ROLE](https://www.postgresql.org/docs/18/sql-alterrole.html),
[asyncpg inherited HOME failure](https://github.com/MagicStack/asyncpg/issues/910).

### Original Blueprint setup

1. Render'da **New → Blueprint** ni oching, GitHub repo: `Azizov-09/coffeup_bot_backend`, branch: `main`, Blueprint path: `render.yaml`. Ushbu Git repo faqat backendni saqlaydi: **Root Directory bo'sh qoladi**, `backend` yozilmaydi.
2. So'ralgan qiymatlarni Render'da kiriting:

   | Kalit | Qiymat |
   |---|---|
   | `BOT_TOKEN` | BotFather bergan haqiqiy token |
   | `BOOTSTRAP_ADMIN_PASSWORD` | O'zingiz yaratgan 12–128 belgili kuchli parol |
   | `ALLOWED_ORIGINS` | Frontend HTTPS manzillari JSON ro'yxati, masalan `["https://coffeeup.uz"]`; faqat Swagger uchun `[]` |

   `BOOTSTRAP_ADMIN_LOGIN=admin`. `APP_DATABASE_PASSWORD` Render tomonidan tasodifiy yaratiladi. `MIGRATION_DATABASE_URL` ichki PostgreSQL manzilidan olinadi. `.env` faylini Gitga yuklamang, localhost DB manzili va lokal parollarni Render'ga ko'chirmang.
3. **Deploy'dan oldin lokal polling botini to'xtating**. Bir token bilan ikki polling ishlamasligi kerak. Lokal PowerShell'da:

   ```powershell
   cd D:\COFFEEUP\backend
   .\scripts\stop-bot.ps1
   ```

4. Blueprint yaratishni tasdiqlang. Avval cheklangan DB roli yaratiladi, migratsiyalar bajariladi, huquqlar qo'llanadi va boshlang'ich admin yaratiladi. Keyin API `0.0.0.0:$PORT` da, bot esa polling rejimida ishga tushadi.
5. Service URL'da `/health`, `/ready`, `/docs` ni oching. `/docs` orqali CSRF olib, `admin` va o'zingiz belgilagan parol bilan kiring. Telegram'da botga `/start` yuboring. Birinchi haqiqiy chekni yuborib, operator API orqali faylni ko'ra olishini tekshiring.

Qayta deploy admin parolini, faol/faol emas holatini yoki mavjud ma'lumotlarni qayta yozmaydi. Admin parolini API orqali o'zgartirgandan keyin ham Render'dagi bootstrap qiymati uni eski holatga qaytarmaydi. `BOT_ENABLED=false` vaqtincha faqat API bilan ishlashga imkon beradi.

API va bot Linux UID 10001 hamda `coffeeup_app` DB roli bilan ishlaydi. Root launcher doimiy disk kataloglari egaligini tayyorlaydi va jarayonlarni kuzatadi. Migration egasi rekvizitlari va bootstrap paroli API/bot muhitidan olib tashlanadi. Biror kerakli jarayon tugasa, ikkinchisi ham to'xtatiladi; platforma butun serviceni qayta ishga tushiradi. SIGTERM ikkala jarayonga uzatiladi. Diskli deploy paytida qisqa uzilish bo'lishi mumkin.

## Demo ko'rinish uchun seeder

Faqat demo/staging bazasida, deploy muvaffaqiyatli bo'lgandan so'ng Render **Shell** ichida:

```sh
ENVIRONMENT=development python -m app.hosting cli seed-demo --credentials-path /var/data/coffeeup/seeds/demo-credentials.json
```

Bu buyruq ishlayotgan API'ning production sozlamalarini o'zgartirmaydi. U 5 kofe, 3 qo'shimcha, admin/ofitsiant/operator/barista/2 mijoz profili va 6 xil holatdagi demo buyurtmalarni bazaga seeder orqali yozadi. `demo_*` hisoblar boshlang'ich parollari yopiq, doimiy `/var/data/coffeeup/seeds/demo-credentials.json` faylida saqlanadi. Parollarni faqat o'z Render Shell sessiyangizda ko'ring. Seeder qayta ishga tushirilsa dublikat yaratmaydi, parollar va tahrirlangan ma'lumotlarni saqlaydi. Demo savdolar hisobotda ko'rinadi; haqiqiy mijozlar uchun ishlatiladigan bazada bu buyruqni ishlatmang.

Qo'shimcha haqiqiy admin yaratish (parol interaktiv so'raladi):

```sh
python -m app.hosting cli create-admin --login another_admin
```

## Haqiqiy katalog va Telegram administratorni ulash

Haqiqiy katalogni avval ko‘rib, so‘ng bir marta import qiling:

```sh
python -m app.hosting cli seed-dev --real --allow-production --dry-run
python -m app.hosting cli seed-dev --real --allow-production
```

Takroriy import mavjud admin tahrirlarini saqlaydi. Narxi noma’lum 13 mahsulot qoralamada qoladi. `SEED_REAL_CATALOG=true` har startupda shu xavfsiz importni aniq yoqadi; odatiy qiymati `false`. Productionda demo cleanup rad etiladi. Katalog illyustratsiyalari Docker image bilan keladi va `/var/data/coffeeup/files`ga ko‘chiriladi.

Boshlang‘ich `admin` hisobini Telegramga ulash uchun Render Shell:

```sh
python -m app.hosting cli link-admin-telegram --login admin --bot-username coffeup_bot
```

Chiqqan bir martalik havolani faqat tegishli admin o‘z shaxsiy Telegram hisobida ochsin. Havola 20 daqiqa amal qiladi. Bot `/admin`ga username bilan vakolat bermaydi; ulangan numeric Telegram ID va joriy faol ADMIN roli kerak.

Web panelda yangi ADMIN yaratilgach, allaqachon ulangan admin botdagi `🔐 Admin ulash` menyusidan yangi hisobning ismi yoki loginini qidirib, havola chiqarishi mumkin. Bu havola ham 20 daqiqalik va bir martalik; uni yangi admin o‘z Telegram akkauntidan ochadi.

Ulanishni bekor qilish:

```sh
python -m app.hosting cli unlink-admin-telegram --login admin
```

`PUBLIC_FRONTEND_URL`ga mavjud web dashboardning haqiqiy HTTPS URLini qo‘ying. Noto‘g‘ri yoki bo‘sh URLda tugma yashiriladi. Yangi buyurtma, chek, support va yakunlangan buyurtma xabarnomalari admin menyusida alohida sozlanadi. Yangi buyurtmalar uchun 10 000 UZS ustama bir marta qo‘llanadi; yetkazish va taksi mijoz uchun bepul, eski buyurtma/to‘lovlar qayta hisoblanmaydi.

## Frontend ulash

Frontend HTTPS orqali ishlasin. `COOKIE_SECURE=true`, `ENVIRONMENT=production` saqlanadi. Sessiya cookie'si `SameSite=Strict`: frontend bilan API uchun bir saytga tegishli HTTPS domenlar (masalan `coffeeup.uz` va `api.coffeeup.uz`) yoki bir originli API proxy kerak. Faqat CORS ro'yxatini o'zgartirish turli saytlardagi cookie cheklovini yechmaydi. Frontend fayllari ushbu tayyorlashda o'zgartirilmagan.

## Saqlash va tekshiruv chegaralari

Doimiy disk faqat belgilangan katalogni saqlaydi. PostgreSQL va disk fayllarini alohida backup qiling. Lokal DB/rasm/cheklar alohida rejalashtirilgan migratsiyasiz ko'chmaydi. Docker image build va Render deploy ushbu Windows kompyuterda Docker mavjud bo'lmagani uchun bajarilmagan; mahalliy Python/PostgreSQL testlari, launcher sinovlari va konfiguratsiya tekshiruvlari alohida bajariladi.

Rasmiy manbalar: [Blueprint YAML](https://render.com/docs/blueprint-spec), [Docker](https://render.com/docs/docker), [doimiy disk cheklovlari](https://render.com/docs/disks), [PostgreSQL ulanishi](https://render.com/docs/postgresql-creating-connecting), [web port](https://render.com/docs/web-services).
