# Клиентский модуль фото-сценария

`photo.js` — референсный ES-модуль для PWA «КБЖУ Дневник». Он не требует сборки
и рассчитан на подключение рядом с `db.js`/`api.js`:

```js
const photo = await import(__sib('photo.js'));
```

## Что добавить в `db.js`

Поднять версию базы (`DB_VERSION = 2`), создать хранилище `photos` в
`onupgradeneeded` и добавить обёртки:

```js
if (!db.objectStoreNames.contains('photos')) {
  db.createObjectStore('photos', { keyPath: 'key' });
}

export function putPhoto(row) {
  return tx(['photos'], 'readwrite', (t) => t.objectStore('photos').put(row));
}
export function getPhoto(key) {
  return openDb().then((db) =>
    reqToPromise(db.transaction('photos').objectStore('photos').get(key))
  );
}
export function deletePhoto(key) {
  return tx(['photos'], 'readwrite', (t) => t.objectStore('photos').delete(key));
}
```

`photo_key` хранится только в локальной записи `entries` и в задаче очереди.
В `POST /api/entries/save` вместо него уходит `photo_id`, полученный после
загрузки снимка в медиатеку.

## Что добавить в `app.js`

- В профиле — карточку «Фото еды»: `photo.loadPhotoSettings()`,
  `photo.savePhotoSettings()`, `photo.checkPhotoConnection()`.
- В форме добавления еды — вкладку «Фото»: `photo.resizePhoto(file)` (768 px
  JPEG, ~130 КБ) → `photo.recognizePhoto({ ..., catalogFoods: photo.collectCatalogFoods(state.foods) })`
  → окно подтверждения с граммами → `photo.savePhotoResult()` и
  `photo.enqueuePhotoUpload()`. В `catalogFoods` попадают публичный каталог и
  личные блюда из `state.foods`; агент проверяет их раньше fooddb.
- В очереди `execTask` добавить `case 'photo_upload'`: взять blob из
  `db.getPhoto(photoKey)`, вызвать `photo.uploadDiaryPhoto(...)` и сохранить
  `photo_id` в `db.setMeta('photo_tmp:' + photoKey, photoId)`. В `entry_save`
  подставить `photo_id` из этого meta и отправить в `/api/entries/save`.
  Повторная загрузка безопасна: сценарий идемпотентен по `client_uuid` + owner.
- В `renderDiary()` — группировка строк через `groupEntriesByPhoto(rows)`.
  Пока фото не загружено, показывать локальный blob из `photos`; после
  синхронизации на другом устройстве — `photo_url` из медиатеки.
- При удалении последней записи группы ставить задачу `photo_delete`:
  `POST /api/entries/photo/delete` удаляет строку `meal-photo` и файл из
  медиатеки (ссылки на файл перестают работать).

## Личные блюда

`collectCatalogFoods(foods)` сжимает `state.foods` до списка
`{id, name, kcal_100, protein_100, fat_100, carb_100}` и передаёт его в
`recognizePhoto` как `user_foods`. Агент возвращает совпадения с
`records: ["user:<id>"]`; модель ставит `fooddb_id: null` и
`source: "user:<id>"`; `validateGuess` считает такую строку сопоставленной, а
`buildPhotoEntries` добавляет `food_id`, чтобы запись ссылалась на личный
продукт каталога.

## Локальный агент

Для Splash рядом лежит `../splash_agent_server.py`: он поднимает
OpenAI-совместимый `POST /v1/chat/completions` на `127.0.0.1:8001`, сам делает
цикл `lookup_foods` → fooddb и возвращает готовый JSON. На этот порт смотрит
HTTPS-туннель. Если используется Unsloth Studio с MCP, туннель направляется на
его порт, а запрос идёт с `mcp_enabled: true` и `mcp_server_ids`.

## Сценарий загрузки снимка

Референс сценария и требования к схеме лежат в `../flows/entries-photo.md`:
`POST /api/entries/photo` (`accept_files: true`, `file_mode: "explicit"`,
`upload_file` без `private`, проверка размера и MIME до сохранения) и
обновление `POST /api/entries/save` для поля `photo_id`.

## Проверка

```bash
node --input-type=module -e "
import fs from 'node:fs';
import { parseModelJson, validateGuess } from './photo.js';
const d = JSON.parse(fs.readFileSync('../eval/2026-12-18-qwen4-splash-borscht.json','utf8'));
console.log(validateGuess(parseModelJson(d.content)).result.totals);
"
```
