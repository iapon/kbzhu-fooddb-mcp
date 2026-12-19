# kbzhu-fooddb-mcp

Минимальный репозиторий к серии статей «КБЖУ Дневник: локальная модель и fooddb».

Цепочка эксперимента:

```
фото → HTTPS-туннель → локальный агент (Splash Qwen4 + fooddb или Unsloth Studio + MCP)
                                                                  ↓
                         JSON с граммами и КБЖУ на 100 г → клиент считает КБЖУ по порции
```

Модель не придумывает калории: она находит блюдо и продукты в [fooddb](https://github.com/eait-fit/fooddb) через MCP или OpenAI-style tool calling, а КБЖУ на 100 г берутся из проверенных записей. Клиент умножает их на граммы, а сжатый снимок 768 px JPEG сохраняет в IndexedDB и отправляет в медиатеку дневника (`client/photo.js`, `flows/entries-photo.md`).

## Что нужно

- macOS, Linux или Windows с Docker и Docker Compose v2 (на маке подойдёт Colima).
- Python 3.9+ для `splash_fooddb_loop.py` и `splash_agent_server.py` (стандартная библиотека, зависимостей нет).
- Splash с моделью `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M`, `mmproj-BF16.gguf`, драфтером `incoai/Qwen4-35B-A3B-DFlash2` и loop-adapter `sliderforthewin/Looped-Qwen4-35B-A3B:mlx/default_t2` (основной вариант из статьи).
- Или Unsloth Studio с vision-моделью и MCP-коннектором, если он у вас уже установлен. Пример запроса к нему лежит в `experiment.py`.

## 1. Установить fooddb

```bash
git clone https://github.com/eait-fit/fooddb.git
cd fooddb
cp deploy/.env.example deploy/.env
printf '\nFOODDB__DEPLOY__BIND=127.0.0.1\nFOODDB__DEPLOY__PORT=8010\n' >> deploy/.env
make install
```

На момент статьи сайт ANSES переехал, и фетчер `ciqual.py` получал 404. Если `/healthz` возвращает 503 из-за CIQUAL, примените патч из `patches/fooddb-ciqual-2026.patch` и пересоберите контейнеры:

```bash
git apply /path/to/kbzhu-fooddb-mcp/patches/fooddb-ciqual-2026.patch
docker compose --project-directory deploy -f deploy/docker-compose.yml build api
docker compose --project-directory deploy -f deploy/docker-compose.yml up -d --no-deps --force-recreate api worker
```

Проверка:

```bash
curl http://127.0.0.1:8010/healthz
curl -G http://127.0.0.1:8010/v1/foods --data-urlencode "q=борщ" -d limit=1
```

В fooddb уже есть 219 рецептов (438 записей en/ru), их значения считаются из ингредиентов и ждут ревью: пока слой `source=recipe` не принят, блюда не видно в поиске. Принимать вручную не обязательно: в `scripts/accept_recipes.py` лежит скрипт, который принимает весь слой рецептов через review API и пересобирает снимок:

```bash
cd fooddb
make cli args='keys create --name kbzhu-install --scope review --rate-limit 6000'
export FOODDB_REVIEW_KEY='...'
python3 /path/to/kbzhu-fooddb-mcp/scripts/accept_recipes.py --url http://127.0.0.1:8010
make cli args='run snapshot'
make cli args='keys revoke kbzhu-install'
```

Скрипт принимает только `source=recipe` (включая 4 записи с флагом `recipe-kcal-outside-band`). `--source all` сливает всю очередь, включая проверки брендов и этикеток, и подходит только для одноразового стенда.

MCP доступен по `http://127.0.0.1:8010/mcp` (Streamable HTTP, без состояния). Для чтения ключ не нужен. Девять инструментов: `search_foods`, `get_food`, `get_product_by_barcode`, `get_record_product`, `health_report`, `review_queue`, `decide_review`, `split_product`, `read_label`.

## 2. Запустить Splash и проверить цикл

В приложении Splash выберите модель, включите loop-adapter `default_t2` и запустите OpenAI-совместимый сервер на `127.0.0.1:8000`:

```bash
curl http://127.0.0.1:8000/v1/models
```

Оптимизированный цикл (один batch-вызов `lookup_foods`, компактный JSON, `reasoning_effort: "none"`):

```bash
python3 splash_fooddb_loop.py --image assets/borscht-bread.jpg \
  --model unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M --out eval/my-run.json
```

У нас на MacBook Air M4 24 ГБ вышло **31,5 с**, 2132 входных и 432 выходных токена: 4 компонента (борщ 300 г, сметана 15 г, укроп 5 г, ржаной хлеб 40 г), итог 251,7 ккал. Сырой прогон лежит в `eval/2026-12-18-qwen4-splash-borscht.json`.

Вариант `--mode native` даёт модели `search_foods` и делает четыре поиска за раунд: **39,0 с**, 4 компонента (`eval/2026-12-18-qwen4-splash-borscht-native.json`). Первый цикл с `get_food` на каждый компонент занимал **65,6 с** и дал 236,5 ккал (`eval/2026-12-18-qwen4-splash-borscht-first.json`). На фото сырников Splash Qwen4 выбрал готовый рецепт `recipe:syrniki` 350 г: **28,9 с**, 843,9 ккал (`eval/2026-12-19-qwen4-splash-syrniki.json`).

`search_foods` уже возвращает КБЖУ на 100 г, поэтому `get_food` в этом сценарии не нужен.

## 3. Локальный агент для PWA

Splash умеет клиентский tool calling, но не серверный MCP. Чтобы PWA ходила на один адрес, рядом лежит `splash_agent_server.py`:

```bash
python3 splash_agent_server.py --port 8001
# опционально: --token "$AGENT_TOKEN", --mode native
```

Он поднимает `POST /v1/chat/completions` на `127.0.0.1:8001`, сам выполняет цикл `lookup_foods` → fooddb → Splash и возвращает готовый JSON в `choices[0].message.content`. На `:8001` направляется HTTPS-туннель (CloudPub, Tuna или доверенный свой). Проверка:

```bash
curl http://127.0.0.1:8001/health
```

Клиентский код для PWA лежит в `client/photo.js`: сжатие фото до 768 px, запрос к агенту, разбор и проверка JSON, расчёт КБЖУ по граммам, сохранение снимка в IndexedDB (`photos`) и записей через существующий `addEntry`. В запрос к агенту передаётся `user_foods`: компактный список локального каталога дневника (`collectCatalogFoods(state.foods)`), включая личные блюда пользователя. Агент проверяет этот список раньше fooddb и возвращает совпадения с `records: ["user:<id>"]` и `user_catalog: true`; для них модель ставит `fooddb_id: null`, а клиент при сохранении подставляет `food_id`. Как подключить модуль к `app.js` и `db.js`, описано в `client/README.md`.

## 4. Сжатый снимок и медиатека дневника

Оригинал фото никуда не загружается. `client/photo.js` пережимает снимок через canvas до 768 px по длинной стороне в JPEG качества 0.82: файл 397 КБ превращается в ~130 КБ, EXIF снимается. Затем `buildPhotoUploadForm` / `uploadDiaryPhoto` отправляют `FormData` на `POST /api/entries/photo`.

Референс сценария и схемы лежит в `flows/entries-photo.md`:

- новая сущность `meal-photo` (`owner`, `client_uuid`, `date`, `meal`, `dish`, `file` → `media`) и необязательное поле `entry.photo`;
- маршрут `POST /api/entries/photo` с `accept_files: true`, `file_mode: "explicit"`, `membersOnly: true`;
- проверка до сохранения байтов: `image/jpeg` и `file_size <= 307200` (300 КБ), иначе 400/413 без мусора в медиатеке;
- идемпотентность по `client_uuid` + owner: повтор после обрыва возвращает существующий `photo_id`, не создавая второй файл;
- `upload_file` кладёт сжатый JPEG в обычную медиатеку (без `private`), `createMealPhoto` связывает файл с владельцем, `respond_json` возвращает `photo_id` и `photo_url`;
- `POST /api/entries/save` принимает необязательный `photo_id`, проверяя владельца; удаление последней записи группы ставит `photo_delete` и удаляет файл из медиатеки.

Очередь: `photo_upload` кладётся раньше `entry_save`; после успеха `photo_id` хранится в `meta['photo_tmp:' + photo_key]` и подставляется в payload записей. Повторы безопасны благодаря идемпотентности сценария.

## 5. Вариант на Unsloth Studio

Если Unsloth Studio уже установлен, можно использовать его:

1. Загрузите vision-модель с поддержкой инструментов; для фото и цепочки вызовов инструментов нужен контекст не меньше 16 384 токенов.
2. В **Settings → Connectors → Custom connector** добавьте HTTP MCP-сервер `FoodDB` с URL `http://127.0.0.1:8010/mcp` и выключенным OAuth. После **Test connection** должно прийти `tool_count: 9`.
3. В **Settings → API** создайте ключ с полным доступом (ключ `inference` отключает инструменты) и сохраните ID MCP-сервера.
4. Запустите пример:

```bash
export UNSLOTH_API_KEY='...'
export UNSLOTH_MCP_SERVER_ID='...'
python3 experiment.py --image assets/borscht-bread.jpg --out eval/my-run.json
```

В запросе нужны `mcp_enabled: true`, `mcp_server_ids`, `enable_tools: false` и `reasoning_effort: "none"`. Пример прогона на `Inkling-2-Mini-GGUF` лежит в `eval/2026-12-18-borscht.json` (313,7 ккал, 3 компонента).

## Ограничения

- Оценка граммов по фото остаётся приблизительной, особенно для составных блюд, соусов и скрытых масел.
- Модель может выбрать близкий продукт из fooddb (например, сметану другой жирности) или не найти редкое блюдо. В интерфейсе нужны правка граммов и понятное сообщение о низкой уверенности.
- Скорость зависит от железа и модели: на нашем MacBook Air M4 (24 ГБ) ответы Splash Qwen4 занимают 29–66 секунд.
- Сжатый снимок занимает около 130 КБ в медиатеке и учитывается в квоте; оригинал фото не загружается. Настройки локальной модели остаются в браузере устройства.

## Файлы

- `splash_fooddb_loop.py` — CLI-цикл Splash + fooddb (batch и `--mode native`).
- `splash_agent_server.py` — локальный OpenAI-совместимый агент для PWA на `:8001` (поддерживает `user_foods`).
- `scripts/accept_recipes.py` — автоматический приём слоя рецептов после установки fooddb.
- `client/photo.js` — референсный клиентский модуль PWA (сжатие, агент, КБЖУ, очередь загрузки фото); `client/README.md` — как встроить.
- `flows/entries-photo.md` — схема `meal-photo` и сценарий загрузки сжатого снимка в медиатеку.
- `experiment.py` — вариант запроса для Unsloth Studio с серверным MCP.
- `patches/fooddb-ciqual-2026.patch` — патч загрузчика CIQUAL.
- `eval/` — сырые прогоны и их описание.
- `assets/borscht-bread.jpg`, `assets/syrniki.jpg` — тестовые фото (см. `PHOTOS.md`).

## Лицензии

- Код в этом репозитории: MIT.
- Тестовые фото: Wikimedia Commons, атрибуция в `PHOTOS.md`.
- fooddb не входит в репозиторий и распространяется отдельно под AGPL-3.0; данные fooddb сохраняют лицензии источников.
