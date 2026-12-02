# Render orqali COFFEEUP backend

`render.yaml` bitta pullik Docker web service va alohida PostgreSQL 18 yaratadi. Web service ichida API va Telegram polling alohida jarayonlarda ishlaydi. Ular bir xil doimiy diskni ishlatadi: `/var/data/coffeeup/files`. Shu sabab API yuklagan rasm/QR botga, bot yuklagan chek esa API operatoriga ko'rinadi. Bitta service instance ishlatiladi.

Tanlangan web reja `1c-2g`, DB reja `0.1c-256mb`, doimiy disk 5 GB. Render yaratish oynasida amaldagi narxni ko'rsatadi. Ushbu Blueprint bepul tarif uchun emas. Mahalliy fayllar va PostgreSQL bazasi Render'ga avtomatik ko'chirilmaydi.

## Deploy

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

Chiqqan bir martalik havolani faqat tegishli admin o‘z shaxsiy Telegram hisobida ochsin. Havola 10 daqiqa amal qiladi. Bot `/admin`ga username bilan vakolat bermaydi; ulangan numeric Telegram ID va joriy faol ADMIN roli kerak. Revocation:

```sh
python -m app.hosting cli unlink-admin-telegram --login admin
```

`PUBLIC_FRONTEND_URL`ga mavjud web dashboardning haqiqiy HTTPS URLini qo‘ying. Noto‘g‘ri yoki bo‘sh URLda tugma yashiriladi. Yangi buyurtma, chek, support va yakunlangan buyurtma xabarnomalari admin menyusida alohida sozlanadi. Yangi buyurtmalar uchun 10 000 UZS ustama bir marta qo‘llanadi; yetkazish va taksi mijoz uchun bepul, eski buyurtma/to‘lovlar qayta hisoblanmaydi.

## Frontend ulash

Frontend HTTPS orqali ishlasin. `COOKIE_SECURE=true`, `ENVIRONMENT=production` saqlanadi. Sessiya cookie'si `SameSite=Strict`: frontend bilan API uchun bir saytga tegishli HTTPS domenlar (masalan `coffeeup.uz` va `api.coffeeup.uz`) yoki bir originli API proxy kerak. Faqat CORS ro'yxatini o'zgartirish turli saytlardagi cookie cheklovini yechmaydi. Frontend fayllari ushbu tayyorlashda o'zgartirilmagan.

## Saqlash va tekshiruv chegaralari

Doimiy disk faqat belgilangan katalogni saqlaydi. PostgreSQL va disk fayllarini alohida backup qiling. Lokal DB/rasm/cheklar alohida rejalashtirilgan migratsiyasiz ko'chmaydi. Docker image build va Render deploy ushbu Windows kompyuterda Docker mavjud bo'lmagani uchun bajarilmagan; mahalliy Python/PostgreSQL testlari, launcher sinovlari va konfiguratsiya tekshiruvlari alohida bajariladi.

Rasmiy manbalar: [Blueprint YAML](https://render.com/docs/blueprint-spec), [Docker](https://render.com/docs/docker), [doimiy disk cheklovlari](https://render.com/docs/disks), [PostgreSQL ulanishi](https://render.com/docs/postgresql-creating-connecting), [web port](https://render.com/docs/web-services).
