# COFFEEUP.UZ backend

Python 3.13, FastAPI, SQLAlchemy 2 async, PostgreSQL, Alembic va Aiogram 3. Barcha manbalar ushbu `backend` ichida. Frontendga tegilmagan.

API shartnomasi: **1.1.0**, [openapi.json](openapi.json), 75 path / 100 operation. Yakuniy tekshiruv va har bir talab holati [TASKS.md](TASKS.md)da. To‘liq production qabul holati uchun Telegram va Docker tekshiruvlari ham kerak.

## Mahalliy ishga tushirish

PowerShell:

```powershell
cd D:\COFFEEUP\backend
.\scripts\start-db.ps1
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.cli create-admin --login admin
.\scripts\start-api.ps1
```

Administrator parolini terminalda o'zingiz kiritasiz (kamida 12 belgi). Seederlar faqat alohida CLI buyrug'i bilan, `ENVIRONMENT=development` muhitida ishlaydi.

```powershell
# Filial, 2 kategoriya, 5 kofe, o'lcham/narxlar va 3 qo'shimcha:
.\.venv\Scripts\python.exe -m app.cli seed-dev
# Katalog va admin/ofitsiant/operator/barista/mijoz hisoblari:
.\.venv\Scripts\python.exe -m app.cli seed-users
# Yuqoridagilar hamda turli holatdagi 6 buyurtma, promo, baho, murojaat, kampaniya qoralamasi:
.\.venv\Scripts\python.exe -m app.cli seed-demo
```

Manbalar `app/seeders/` ichida. Bu yozuvlar PostgreSQL bazasiga saqlanadi va haqiqiy API orqali ko'rinadi. Seeder ilova startida avtomatik ishga tushmaydi. `seed_records` jadvalidagi barqaror kalitlar qayta ishga tushirganda dublikatni oldini oladi; admin tahrirlagan nomlar, narxlar, buyurtma holatlari, parollar va bekor qilingan xodim ruxsatlari saqlanadi. `refresh-demo-menu` eski buyrug'i ham shu katalog seederini chaqiradi.

| Login | Rol | Vazifasi |
|---|---|---|
| `demo_admin` | `ADMIN` | To'liq boshqaruv |
| `demo_waiter` | `WAITER` | O'z filialida buyurtma yaratish, qabul qilish, topshirish, to'lanmagan buyurtmani bekor qilish |
| `demo_operator` | `OPERATOR` | O'z filiali buyurtmalari va qo'lda to'lov tekshiruvi |
| `demo_barista` | `BARISTA` | O'z filialida tayyorlash va tayyor deb belgilash |
| `demo_customer`, `demo_customer_2` | `CUSTOMER` | Mijoz profillari |

Boshlang'ich tasodifiy parollar faqat `.local/demo-credentials.json`ga yoziladi; Argon2id hashlar bazada saqlanadi. Fayl Gitdan chiqarilgan, Windows ACL yoki POSIX fayl ruxsatlari bilan himoyalangan. Qayta seed qilish parollarni yangilamaydi; hisob paroli keyin o'zgartirilgan bo'lsa, fayldagi boshlang'ich parol eskiradi. `.local` va bazani birga saqlang. Ofitsiant to'lov tasdiqlash/refund, chek fayllari, moliyaviy hisobot va xodimlar boshqaruviga kira olmaydi. `WAITER` alohida rol: frontend API qaytargan shu qiymatni ishlatadi.

Demo buyurtmalar ilovaning narxlash, checkout, to'lov va holat almashtirish xizmatlari orqali yaratiladi. Buyurtmalar `DEMO SEED` bilan belgilanadi; naqd to'lov yozuvlari sinov uchun, haqiqiy savdo emas. Bonuslar yakunlash xizmati orqali hisoblanadi. Seeder Telegram xabarlari yubormaydi va bildirishnoma navbatiga yozmaydi; hech bir demo hisobga Telegram ID biriktirilmaydi. Karta/QR rekvizitlari va mavjud to'lov sozlamalari o'zgartirilmaydi.

Mahalliy Python `.python313`, virtual muhit `.venv`, alohida PostgreSQL 18.7 binarlari va ma’lumotlari `.postgres` ichida. Klaster faqat `127.0.0.1:55432`ni tinglaydi. Development va test bazalari alohida. `.env`da tasodifiy lokal rekvizitlar bor; Gitga kiritilmaydi. Tizimdagi boshqa PostgreSQL xizmati o‘zgartirilmagan.

- API: http://127.0.0.1:8000/api/v1
- Swagger: http://127.0.0.1:8000/docs
- OpenAPI: http://127.0.0.1:8000/openapi.json
- Sog‘liq: `/health`; baza va migratsiya holati: `/ready`.

API to‘xtatish: `api.pid`dagi jarayon identifikatorini `api.stdout.log`/`api.stderr.log` bilan solishtirib, shu jarayonni to‘xtating. Baza to‘xtatish faqat ushbu klaster uchun:

```powershell
& '.\.postgres\distribution18.7\pgsql\bin\pg_ctl.exe' -D 'D:\COFFEEUP\backend\.postgres\data' -m fast stop
```

## Boshqa muhitda o‘rnatish

```powershell
uv sync --frozen --extra ocr
# .env.example dan .env yarating, PostgreSQL URLlarini to‘ldiring.
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.cli create-admin --login admin
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`DATABASE_URL` runtime `coffeeup_app` roliga, `MIGRATION_DATABASE_URL` esa migratsiya egasiga tegishli. `app.cli provision-db` egasi orqali runtime rolini yaratadi va jadval ruxsatlarini beradi; parol terminaldan yoki `APP_DATABASE_PASSWORD`dan olinadi. Runtime rolda superuser, rol yaratish, baza yaratish va o‘zgarmas tarixni yangilash/o‘chirish huquqi yo‘q. Production API/bot konteyneriga egasining rekvizitlari berilmaydi.

## Telegram

Rasmiy mijoz aloqa raqami `system_settings.contact_phone`da saqlanadi; boshlang‘ich
qiymati `+998990824411`. Botdagi `📞 Aloqa`, buyurtma tasdig‘i, buyurtmalar va yordam
bo‘limlari shu yagona manbadan foydalanadi. ADMIN mavjud `GET /api/v1/settings` va
`PATCH /api/v1/settings` orqali `contact_phone`ni o‘zgartiradi (joriy `version`,
`bonus_percent`, `referral_reward` va CSRF tokeni bilan). Raqam xalqaro formatga
normallashtiriladi; eski mijozlar bu maydonni yubormasa, saqlangan raqam o‘zgarmaydi.
Yangi migratsiya faqat aloqa ustunini qo‘shadi; adminning Telegram ID’si, mavjud
buyurtma, to‘lov va katalog yozuvlarini qayta yozmaydi. Yangilanishdan so‘ng `/start`
yangi mijoz menyusini ko‘rsatadi.

`.env`ga haqiqiy `BOT_TOKEN` yozing:

```powershell
.\.venv\Scripts\python.exe -m app.bot
```

Tokensiz buyruq `BLOCKED` bilan chiqadi va Telegramga ulanmaydi. Token chatga yoki Gitga yozilmaydi. `/start`, `/menu`, `/cart`, `/orders`, `/profile`, `/support`, `/promo KOD`, `/bonus SUMMA` mavjud. Telefon uchun foydalanuvchining o‘z Telegram kontakti talab etiladi. Savat bazada saqlanadi; filial/variant tanlash va tasdiqlash oynasining vaqtinchalik holati xotirada turadi. Qayta ishga tushganda tanlovni qayta boshlash mumkin.

Bot va HTTP bir xil narxlash, checkout, bonus, manzil va chek xizmatlarini chaqiradi. Tasdiqlashda savatning aniq nusxasi va idempotency kaliti saqlanadi. Takroriy tugma bosilishi yangi buyurtma yaratmaydi. Xodimlar buyurtmani himoyalangan HTTP API orqali boshqaradi.

## Frontend integratsiyasi

Brauzer `credentials: "include"` bilan so‘rov yuboradi. Frontend o‘z tomonidan bir xil originli Vite/reverse proxy ishlatishi kerak; bu repo frontend konfiguratsiyasini o‘zgartirmaydi.

1. `GET /api/v1/auth/csrf` → `csrf_token`.
2. `POST /api/v1/auth/login`ga `{login,password}` va `X-CSRF-Token` yuboring.
3. Login ortidan yana `GET /api/v1/auth/csrf` qilib, sessiyaga bog‘langan tokenni oling.
4. Har bir o‘zgartiruvchi so‘rovga `X-CSRF-Token` qo‘shing. Yangi CSRF so‘rovi oldingi tokenni yangilaydi.
5. Checkout uchun avval `/orders/quote`, so‘ng qaytgan `total`ni `expected_total` qilib `/orders`ga yuboring. `Idempotency-Key` kamida 8 belgi.
6. To‘lov tasdig‘i/rad etish/refund uchun ham `Idempotency-Key`, joriy `version` va aniq `amount` kerak.
7. PATCH, archive, holat o‘zgarishlari `version` talab qiladi. Konflikt — HTTP 409. Rasm/QR yuklash uchun `?version=N`.

Xatolar `{code,message,details}` formatida. Narxlar butun UZS, vaqtlar UTC ISO-8601; hisobot sana filtrlari Asia/Tashkent kunlari bo‘yicha. Ro‘yxatlar `page`, `page_size`, `search`, `sort`ni qo‘llaydi; tegishli buyurtma/to‘lov/hisobotlarda filial, holat va sana filtrlari bor. `PATCH` resurs sxemasidagi tahrirlanadigan maydonlarning to‘liq to‘plamini oladi. Buyurtma PATCH faqat izoh va tayyorlash vaqtini o‘zgartiradi; narxli tarkib o‘zgartirilmaydi.

## To‘lovlar va xavfsizlik

- Faqat naqd, kartaga qo‘lda o‘tkazma, haqiqiy QR. Click/Payme/bank API yoki avtomatik tasdiqlash yo‘q.
- Administrator `/payment-settings` orqali oluvchi va kartani sozlaydi; QR usuliga haqiqiy QR rasm yuklaydi. Dastlab barcha transfer usullari o‘chirilgan. Buyurtma oluvchi rekvizitlarini o‘zgarmas nusxa sifatida saqlaydi.
- Chek yuklash to‘lovni faqat `PENDING_VERIFICATION` qiladi. Operator haqiqiy tushumni tekshirganidan keyin tasdiqlaydi. PIN/CVV/OTP olinmaydi.
- Transfer tasdiqlanmasdan tayyorlash boshlanmaydi; naqd buyurtma tayyorlanishi mumkin. Yakunlash uchun to‘lov tasdiqlangan bo‘lishi kerak. Yetkazish buyurtmasi `DELIVERING`dan o‘tadi.
- Pulli buyurtmani bekor qilishdan oldin haqiqiy refund qayd etiladi. Bonus mukofoti allaqachon boshqa joyda sarflangan bo‘lsa, refund `BONUS_RECONCILIATION_REQUIRED` bilan to‘xtaydi; manfiy balans yozilmaydi. Bu holat administratorning alohida moliyaviy muvofiqlashtirishini talab qiladi.
- Narxlar faqat bazadagi variant/qo‘shimchalardan hisoblanadi. Bonus, promo, checkout va to‘lovlar PostgreSQL tranzaksiya qulfi bilan ketma-ket bajariladi. Bu monolit uchun xavfsiz boshlang‘ich yechim; katta yuklamada nozikroq qulflashni o‘lchab joriy qilish kerak.
- Cheklar yopiq saqlanadi, autentifikatsiya va buyurtma egasi/filial huquqi tekshiriladi. Barista chek, telefon, manzil yoki moliyaviy hisobotni olmaydi. Barista buyurtmasida mijoz izohi ham yashiriladi.
- Fayllar: 8 MiB, JPEG/PNG yoki faol elementlari rad etiladigan PDF (10 sahifagacha). Nomlar tasodifiy, SHA-256 takrorni ushlaydi, rasm o‘lchami cheklangan. PDF xavfsizlik tekshiruvi to‘liq CDR/antivirus o‘rnini bosmaydi; cheklar attachment sifatida beriladi.
- OCR faqat yordamchi ogohlantirish. `TESSERACT_CMD` yoki PATHdagi Tesseract va `pytesseract` kerak. Summa, sana, reference, ishonchlilik va xatolar saqlanadi. PDF OCR rendereri qo‘shilmagan; qo‘lda tekshirish ishlaydi. Docker tasvirida Tesseract o‘rnatish ko‘zda tutilgan, mahalliy Tesseract yo‘q.
- Bildirishnomalar bazada; qayta urinish va Telegram `RetryAfter` qo‘llanadi. Yetkazish at-least-once: yuborilgach, DB commitdan oldingi uzilishda dublikat xabar bo‘lishi mumkin. Sakkiz muvaffaqiyatsiz urinishdan keyin vazifa operator nazoratini talab qiladi.
- Mukofot faqat to‘langan, yakunlangan buyurtmadan keyin. Refund mukofotlarni teskari yozuvlar bilan qaytaradi. Kampaniyalar developmentda yuborilmaydi; navbat ham jo‘natish paytida rozilikni qayta tekshiradi.
- GPS masofasi to‘g‘ri chiziq masofasi, yo‘l masofasi emas. GPSsiz matnli manzil qabul qilinadi, tekshiruv operatorga bog‘liq. Olib ketish GPS talab qilmaydi. Filial ish vaqti har kun uchun bir xil; teng ochilish/yopilish vaqti 24 soatni bildiradi.

## Tekshirish

```powershell
.\.venv\Scripts\python.exe -m ruff check app tests migrations
.\.venv\Scripts\python.exe -m mypy app
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\python.exe -m pip_audit --cache-dir .cache\pip-audit
```

Testlar faqat alohida lokal `*_test` bazada ishlaydi; production yoki development bilan teng URL rad etiladi. Migratsiya testi tasodifiy nomli alohida test bazasini yaratadi va faqat shu bazani o‘chiradi. Telegram adapter va notification testlari soxta transport bilan bajariladi; haqiqiy Telegram smoke testi tokensiz bajarilmagan.

## Development hisoblari va qabul testi

Hisoblar `dev_admin`, `dev_operator`, `dev_barista`, `dev_customer`. Tasodifiy parollar `.local/credentials.json`da, Gitdan chiqarilgan va Windows fayl ruxsatlari bilan himoyalangan. Parolni faqat o‘z lokal terminalingizda ko‘ring; chat yoki commitga ko‘chirmang. Operator/barista katalog seederi yaratgan filialga biriktirilgan. Bu hisoblar productionda yaratilmaydi.

```powershell
# Faqat development: hisoblarni yaratadi yoki parollarini yangilaydi.
.\.venv\Scripts\python.exe -m app.cli seed-acceptance
# Ishlayotgan 127.0.0.1:8000 APIga haqiqiy HTTP qabul testi:
.\.venv\Scripts\python.exe -m scripts.live_acceptance
```

Qabul testi barcha ma’lumotlarni `SYNTHETIC DEVELOPMENT ONLY - NO REAL FUNDS` deb belgilaydi. Bankka pul yubormaydi. Sintetik QR yuklash namunasi to‘lov kodi emas. Test ortidan transfer usullari avvalgi faol/faol emas holatiga qaytadi; yangi sintetik hisoblarda ular o‘chirilgan bo‘ladi. `NEW` buyurtma va `PENDING_VERIFICATION` chek Gemini integratsiyasi uchun qoldiriladi. Xususiy dalil `.local/live-acceptance.json`da.

## Backup va restore

Backupni yopiq `.local`da saqlang va boshqa joyga ko‘chirganda shifrlang. Parol terminalda so‘raladi; buyruqqa ochiq parol yozmang.

```powershell
& '.\.postgres\distribution18.7\pgsql\bin\pg_dump.exe' -h 127.0.0.1 -p 55432 -U coffeeup_app -d coffeeup_dev -W -Fc -f .local\coffeeup_dev.dump
Compress-Archive -Path storage\private -DestinationPath .local\private-files.zip
# Faqat yangi, bo‘sh restore bazasi; ishlayotgan dev/prod bazaga restore qilmang.
& '.\.postgres\distribution18.7\pgsql\bin\createdb.exe' -h 127.0.0.1 -p 55432 -U coffeeup -W coffeeup_restore
& '.\.postgres\distribution18.7\pgsql\bin\pg_restore.exe' -h 127.0.0.1 -p 55432 -U coffeeup -W -d coffeeup_restore --no-owner --no-acl .local\coffeeup_dev.dump
```

Baza dumpi va fayl arxivi birgalikda kerak. Fayllarni avval alohida review papkasiga oching; bazadagi fayl nomlari bilan mosligini tekshiring. Tiklangan bazani tekshirgandan keyin runtime ruxsatlarini `provision-db` orqali bering. Backup/restore buyruqlari hujjatlashtirilgan; real backup/restore hali bajarilmagan.

## Docker

URL-safe tasodifiy ikki parolni `POSTGRES_PASSWORD` va `APP_DATABASE_PASSWORD`ga belgilang. Productionda `COOKIE_SECURE=true`, `ENVIRONMENT=production`, `ALLOWED_ORIGINS=["https://coffeeup.uz"]`. HTTPS reverse proxy talab etiladi.

```powershell
docker compose up -d --build api
docker compose run --rm api python -m app.cli create-admin --login admin
# Token sozlangandan keyin:
docker compose --profile bot up -d bot
```

Compose alohida migratsiya xizmatini kutadi; baza va yopiq fayllar named volumeda saqlanadi. PostgreSQL porti tashqariga ochilmaydi, API faqat loopbackda. Konteynerlar nonroot foydalanuvchida ishlaydi. Ushbu kompyuterda Docker mavjud emas: tasvirni build/run tekshiruvi bajarilmagan.

Rasmiy tayanchlar: [FastAPI cookie javoblari](https://fastapi.tiangolo.com/advanced/response-cookies/), [SQLAlchemy async sessiyalari](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html), [Aiogram polling](https://docs.aiogram.dev/en/latest/dispatcher/dispatcher.html), [uv Docker qo‘llanmasi](https://docs.astral.sh/uv/guides/integration/docker/), [PostgreSQL Windows binarlari](https://www.postgresql.org/download/windows/).

## Haqiqiy katalog, buyurtma narxi va Telegram admin (2026-12-02)

Checkout narxini HTTP API va Telegram bir xil `orders.price` / `orders.checkout` xizmatlari orqali hisoblaydi:

```text
jami = mahsulotlar + 10 000 so‘m buyurtma ustamasi − chegirma − sarflangan bonus
yetkazib berish = 0; qo‘shimcha taksi haqi = 0
```

Ustama butun buyurtmaga bir marta qo‘shiladi; mahsulot, variant va qo‘shimcha narxlari o‘zgarmaydi. Quote va order javoblarida `order_surcharge` alohida keladi. Naqd/karta/QR uchun `Payment.amount` yakuniy summaga teng. Takroriy `Idempotency-Key` mavjud buyurtmani qaytaradi. Tarixiy buyurtmalar migratsiyada `order_surcharge=0` oladi, eski yetkazish/to‘lov summalari saqlanadi. Moliyaviy snapshotlarni DB triggerlari o‘zgartirishdan himoyalaydi. Mahsulotlar hisobotiga ustama mahsulot tushumi sifatida qo‘shilmaydi.

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.cli seed-dev --real --dry-run
.\.venv\Scripts\python.exe -m app.cli seed-dev --real
```

Manifest: `app/seeders/real_catalog.json`. 6 kategoriya, 16 mahsulot, har biriga 800×800 WebP illyustratsiya mavjud. Rasmlar haqiqiy COFFEEUP mahsulotining tasdiqlangan fotosi emas; manba va foydalanish izohi manifestda yozilgan. Aniq narxli Moxito (25 000), Ays latte (25 000), Espresso (20 000) faol; qolgan 13 mahsulot tasdiqlangan narx kiritilguncha qoralama. M transport kaliti mavjud sxemadagi bitta porsiyani bildiradi, ml hajmini taxmin qilmaydi. Sotuvga chiqarishdan oldin admin narx va mos variantni tasdiqlaydi.

Takroriy seed admin tahrirlarini saqlaydi. `--update` manifest qiymatlarini ataylab qayta qo‘llaydi. `--archive-demo` faqat developmentda barqaror seed identifikatorlari bilan belgilangan eski demo mahsulot/qo‘shimchalarni arxivlaydi; buyurtma va moliyaviy tarixni o‘chirmaydi. Production import faqat `--allow-production` bilan ishlaydi. Render avtomatik importi `SEED_REAL_CATALOG=false` bo‘lganda o‘chiq; rasmlar Docker image ichida kelib, mavjud doimiy media katalogiga nusxalanadi.

Telegram `/admin` menyusi: buyurtmalar va hayot sikli, chek/naqd to‘lovni tasdiqlash, narx va rasm tahriri, mahsulot mavjudligi, mijozlar/qidiruv/tarix, murojaatlar/javoblar, haqiqiy hisobotlar va doimiy xabarnoma sozlamalari. Har callbackda faol ADMIN roli va shaxsiy chat tekshiriladi. To‘lov, narx o‘zgarishi, bekor qilish va ulanishni uzish tasdiq talab qiladi. Chek JPEG/PNG yoki PDF sifatida ochiladi; GPS alohida Telegram lokatsiyasi va xarita tugmasi bilan ko‘rsatiladi. Rangli tugmalarni eski server rad etsa, oddiy tugmalarda ayni amallar qayta yuboriladi. Uzun admin matnlari HTMLni buzmasdan bo‘linadi.

Bir botning o‘zida 4 umumiy transport handleri bor: admin xabar/callback va mijoz xabar/callback. Buyurtma xabarnomalari tranzaksiyadan keyin outbox orqali yuboriladi; keyingi holatlar mavjud admin xabarini tahrirlaydi. Juda uzun buyurtmaning xabarnomasida birinchi sahifa ko‘rsatiladi, tafsilotlar tugmasi to‘liq tarkibni ochadi. Yetkazish at-least-once cheklovi yuqorida hujjatlashtirilgan.

Web panelda yangi faol ADMIN akkauntini yarating. Telegram admin menyusidagi `🔐 Admin ulash` orqali uning ismi yoki web loginini qidirib, bir martalik havola chiqaring. Havolani faqat yangi adminning o‘ziga yuboring; u havolani ochganda Telegram IDsi avtomatik ulanadi. Username vakolatni tasdiqlash uchun ishlatilmaydi.

Birinchi adminni yoki bot menyusidan foydalana olmaydigan adminni lokal terminaldan ulash uchun:

```powershell
.\.venv\Scripts\python.exe -m app.cli link-admin-telegram --login dev_admin --bot-username coffeup_bot
# Ulanishni bekor qilish:
.\.venv\Scripts\python.exe -m app.cli unlink-admin-telegram --login dev_admin
```

Chiqqan havolani tegishli administrator o‘z Telegram hisobida ochadi; 20 daqiqadan keyin eskiradi va bir marta ishlaydi. Token bazada faqat hash sifatida saqlanadi. `@ibragimov_kh` uchun ham shu tartib kerak; username asosida avtomatik ulash yo‘q. `PUBLIC_FRONTEND_URL`ga mavjud dashboardning HTTPS manzili yozilsa, oddiy URL tugmasi chiqadi; mavjud web autentifikatsiyasi ishlaydi. Frontend va Mini App fayllari o‘zgartirilmagan.

## Render deploy

Render Blueprint va Docker sozlamalari [RENDER.md](RENDER.md), [render.yaml](render.yaml) va [Dockerfile.render](Dockerfile.render) fayllarida tayyorlangan.
