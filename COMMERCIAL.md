# Тестове розгортання для однієї компанії

Гілка commercial-v1. Кожній компанії потрібні власні каталог, проєкт Compose, порт і томи. Це пілот для локальної перевірки. Вбудованої ізоляції кількох компаній в одній CRM ще немає.

## Перший запуск у Windows

З каталогу робочої CRM в PowerShell з установленими Git і Docker Desktop у режимі Linux containers виконайте

```powershell
git fetch origin
git worktree add --track -b commercial-v1 ..\web_search-commercial origin/commercial-v1
cd ..\web_search-commercial
Copy-Item commercial.env.example .env
notepad .env
```

Використовуйте ці команди лише для створення нової папки. Для наступних запусків перейдіть у неї. Задайте у .env два різні довгі випадкові паролі CRM_ADMIN_PASSWORD і POSTGRES_PASSWORD. Вкажіть CRM_COMPANY_ID (1–64 малі латинські літери, цифри, дефіс або підкреслення) і CRM_COMPANY_NAME (до 64 символів). Назва видима до входу та в меню. ID після першого запуску закріплюється за базою. Паролі ініціалізують нові бази. Зміна .env сама по собі не змінює паролі наявних облікових записів.

```powershell
docker compose -p cvit-demo config --quiet
docker compose -p cvit-demo up -d --build
docker compose -p cvit-demo ps
docker compose -p cvit-demo logs --tail 40 app
```

Відкрийте http://127.0.0.1:8010/crm/ на цьому ПК. Логін admin. Проєкт стартує порожнім. Робочі прайси, паролі постачальників, Telegram і параметри 1С не підхоплюються з іншого каталогу. Compose передає тільки перелічені в compose.yaml змінні. Для іншої компанії змініть також назву проєкту після -p і CRM_PORT. Для зупинки використовуйте docker compose -p cvit-demo down без -v, щоб зберегти томи.

## Межі міграції

За відсутності CRM_POSTGRES_DSN звичайна SQLite-інсталяція продовжує працювати. У Compose на старті версія 1 переносить лише client_sales (вручну внесені продажі клієнтів) зі своєї SQLite в PostgreSQL, звіряє кількість рядків і налаштовує наступний ID. Повторний запуск перевіряє прив’язку в kv і crm_migrations. Решта CRM, каталог, шаблони і дані 1С залишаються в SQLite.

Для перевірки на копії зупиніть вихідну CRM, зробіть повну резервну копію і працюйте лише з її дублікатом в ізольованому середовищі. Підключайте окрему порожню PostgreSQL. Вже під час першої спроби переходу CRM записує ідентифікатор у SQLite. При збої відновіть підключення і повторіть запуск з тією самою парою баз. Для скасування до початку нових записів поверніть вихідну копію. Після переходу таблиця продажів у робочій SQLite застаріває. Старий код на цій базі не запускайте. Автоматичного зворотного перенесення немає.

## Резервування

Щоденна копія crm.db включає актуальні на момент копіювання продажі з PostgreSQL. Вона зберігає прив’язку до PostgreSQL. Для повного відновлення потрібні узгоджені копії обох баз і файлів. Зупиніть застосунок і збережіть копії поза репозиторієм у захищеному каталозі.

```powershell
docker compose -p cvit-demo stop app
docker compose -p cvit-demo exec -T db pg_dump -U cvit -d cvit -Fc -f /tmp/sales.dump
docker compose -p cvit-demo cp db:/tmp/sales.dump ..\sales.dump
docker compose -p cvit-demo exec -T db rm /tmp/sales.dump
```

До відновлення роботи збережіть також томи state, portals, prices, logos і окремо конфігурацію .env. Потім виконайте docker compose -p cvit-demo start app. Перевіряйте відновлення на окремому проєкті з порожньою базою через pg_restore і відповідними томами до запуску app.

## Тести

Для інтеграційного тесту в окремому середовищі Linux встановіть python -m pip install -r requirements-commercial.txt pgserver і виконайте python -m unittest discover. Тест запускає тимчасовий PostgreSQL на локальному порту під звичайним користувачем. Без pgserver інтеграційний тест пропускається.
