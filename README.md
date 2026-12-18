# kbzhu-fooddb-mcp

Минимальный репозиторий к серии статей «КБЖУ Дневник: локальная модель и fooddb».

Цепочка эксперимента:

```
фото → Unsloth Studio (OpenAI-совместимый API) → MCP fooddb → JSON с граммами и КБЖУ на 100 г
                                                                  ↓
                                         клиент умножает на граммы и показывает итог
```

Модель не придумывает калории: она находит блюдо и продукты в [fooddb](https://github.com/eait-fit/fooddb) через MCP, а КБЖУ на 100 г берутся из проверенных записей.

## Что нужно

- macOS, Linux или Windows с Docker и Docker Compose v2 (на маке подойдёт Colima).
- [Unsloth Studio](https://unsloth.ai) с vision-моделью, умеющей вызывать инструменты. В статье использована уже скачанная `unsloth/Inkling-2-Mini-GGUF` (UD-IQ3_XXS).
- Python 3.9+ только для `experiment.py` (стандартная библиотека, зависимостей нет).

## 1. Установить fooddb

```bash
git clone https://github.com/eait-fit/fooddb.git
cd fooddb
cp deploy/.env.example deploy/.env
printf '\nFOODDB__DEPLOY__BIND=127.0.0.1\nFOODDB__DEPLOY__PORT=8010\n' >> deploy/.env
make install
```

Если на момент чтения в `ciqual.py` ещё старый адрес и `/healthz` возвращает 503, примените патч из `patches/fooddb-ciqual-2026.patch` и пересоберите контейнеры:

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

Рецепты в fooddb собираются из ингредиентов и попадают в очередь ревью: пока значения не приняты, блюда не видно в поиске. Создайте ключ с правом `review`, примите слой `source=recipe` через `POST /v1/review/{id}` с `{"decision":"accept","by":"kbzhu-agent"}` и пересоберите снимок:

```bash
cd fooddb
make cli args='keys create --name review --scope review'
# ... принять все observation_id из GET /v1/review?source=recipe&limit=1000
make cli args='run snapshot'
```

## 2. Настроить Unsloth Studio

1. Загрузите `unsloth/Inkling-2-Mini-GGUF` (UD-IQ3_XXS) в Unsloth Studio. Для фото и вызовов инструментов понадобится контекст не меньше 16 384 токенов.
2. В **Settings → Connectors → Custom connector** добавьте HTTP MCP-сервер:
   - URL: `http://127.0.0.1:8010/mcp`
   - OAuth: выключен
   - токен для локального чтения не нужен
   Нажмите **Test connection**: должно прийти `tool_count: 9`.
3. В **Settings → API** создайте API-ключ. Для серверного цикла MCP нужен ключ с полным доступом (ключ `inference` отключает инструменты).
4. Сохраните ID MCP-сервера из списка коннекторов: он понадобится в `UNSLOTH_MCP_SERVER_ID`.

Загрузка модели через API (альтернатива интерфейсу):

```bash
curl -X POST http://127.0.0.1:8888/api/inference/load \
  -H "Authorization: Bearer $UNSLOTH_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model_path":"unsloth/Inkling-2-Mini-GGUF","gguf_variant":"UD-IQ3_XXS","max_seq_length":16384,"cache_type_kv":"q4_0"}'
```

## 3. Повторить эксперимент

```bash
export UNSLOTH_API_KEY='sk-unsloth-...'
export UNSLOTH_MCP_SERVER_ID='7d0d9514aa8540e6'
python3 experiment.py --image assets/borscht-bread.jpg --out eval/my-run.json
```

Скрипт отправляет фото в Unsloth, включает MCP-инструменты fooddb и печатает разбивку по компонентам и итог. Ключ читается из переменной окружения и никуда не выводится.

### Что получилось у нас

- Модель: `unsloth/Inkling-2-Mini-GGUF` (UD-IQ3_XXS), контекст 16 384.
- Ответ на фото борща с хлебом: 167,6 с, 11 244 входных и 1 120 выходных токенов, 3 вызова `search_foods` и 3 вызова `get_food`.
- Компоненты: борщ 300 г (46,98 ккал/100 г), сметана лёгкая 30 г (136 ккал/100 г), ржаной хлеб 60 г (220 ккал/100 г).
- Итог на клиенте: **313,7 ккал**, белки 13,0 г, жиры 9,5 г, углеводы 40,8 г.
- На контексте 8 192 токенов модель находила продукты, но ответы `get_food` уже не помещались в окно: она вернула `null` и `confidence: low`. Это воспроизводимая находка, а не баг парсера.

Полный ответ модели и статистика лежат в `eval/2026-12-18-borscht.json`. Второй прогон того же фото дал 300,1 ккал (сметана 20 г вместо 30), а фото сырников модель разложила на творог, муку, яйцо и изюм: 572,2 ккал за 205 с, результат в `eval/2026-12-18-syrniki.json`.

## Ограничения

- Это эксперимент для статьи, а не готовый медицинский сервис. Оценка граммов по фото остаётся приблизительной, особенно для составных блюд, соусов и скрытых масел.
- Модель может выбрать близкий продукт из fooddb (например, сметану другой жирности) или не найти редкое блюдо. В интерфейсе нужна правка граммов и понятное сообщение о низкой уверенности.
- Скорость зависит от железа и размера контекста. Для продакшена стоит подобрать модель полегче и/или уменьшить изображение перед отправкой.

## Файлы

- `experiment.py` — запрос с фото, разбор JSON и расчёт итога.
- `eval/2026-12-18-borscht.json` — результат первого прогона.
- `patches/fooddb-ciqual-2026.patch` — патч загрузчика CIQUAL для fooddb на момент статьи.
- `assets/borscht-bread.jpg` — тестовое фото, автор Juerg Vollmer, CC BY-SA 2.0, через Wikimedia Commons (см. `PHOTOS.md`).

## Лицензии

- Код в этом репозитории: MIT.
- Тестовое фото: CC BY-SA 2.0, Juerg Vollmer, Wikimedia Commons.
- fooddb не входит в репозиторий и распространяется отдельно под AGPL-3.0; данные fooddb сохраняют лицензии источников.

## Быстрый вариант на Mac: Qwen4-35B-A3B через Splash

На MacBook Air M4 24 ГБ модель `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M` (MoE, около 3 млрд активных параметров) в Splash с DFlash2 и loop-adapter `sliderforthewin/Looped-Qwen4-35B-A3B:mlx/default_t2` дает 24–29 tok/s на тексте и 13–16 tok/s на фото. Оптимизированный цикл фото → fooddb → JSON занимает 31,5 с: один batch-вызов `lookup_foods(names=[...])`, компактный JSON и 4 компонента с точными КБЖУ (см. `eval/2026-12-18-qwen4-splash-borscht.json`). Вариант без batch-обёртки (`--mode native`, 4 параллельных `search_foods`) занимает 39,0 с.

Скрипт `splash_fooddb_loop.py` отправляет картинку и инструменты `search_foods` / `get_food` в OpenAI-совместимый API Splash на `127.0.0.1:8000`, сам вызывает REST fooddb на `127.0.0.1:8010` по `tool_calls` и возвращает результат как `tool`-сообщение. Запуск:

```bash
python3 splash_fooddb_loop.py --image assets/borscht-bread.jpg \
  --model unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M
```

Подойдет любой локальный агент с vision-моделью и MCP или OpenAI-style tool calling; КБЖУ по граммам по-прежнему считает клиент.
