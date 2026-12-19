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
export function getAllPhotos() {
  return openDb().then((db) =>
    reqToPromise(db.transaction('photos').objectStore('photos').getAll()).then((rows) => rows || [])
  );
}
export function deletePhoto(key) {
  return tx(['photos'], 'readwrite', (t) => t.objectStore('photos').delete(key));
}
```

`photo_key` хранится только в локальной записи `entries`. `entryPayload()` в
`app.js` собирает поля явно, поэтому ключ снимка не уходит в
`POST /api/entries/save`.

## Что добавить в `app.js`

- В профиле — карточку «Фото еды»: `photo.loadPhotoSettings()`,
  `photo.savePhotoSettings()`, `photo.checkPhotoConnection()`.
- В форме добавления еды — вкладку «Фото»: `resizePhoto(file)` →
  `recognizePhoto()` → окно подтверждения с граммами → `savePhotoResult()`.
- В `renderDiary()` — группировку строк через `groupEntriesByPhoto(rows)`:
  для группы с `photoKey` показать миниатюру из `photos` и сумму `kcal` рядом.
- При удалении последней записи группы удалять и снимок (`db.deletePhoto`).

## Локальный агент

Для Splash рядом лежит `../splash_agent_server.py`: он поднимает
OpenAI-совместимый `POST /v1/chat/completions` на `127.0.0.1:8001`, сам делает
цикл `lookup_foods` → fooddb и возвращает готовый JSON. На этот порт смотрит
HTTPS-туннель. Если используется Unsloth Studio с MCP, туннель направляется на
его порт, а запрос идёт с `mcp_enabled: true` и `mcp_server_ids`.

## Проверка

```bash
node --input-type=module -e "
import fs from 'node:fs';
import { parseModelJson, validateGuess } from './photo.js';
const d = JSON.parse(fs.readFileSync('../eval/2026-12-18-qwen4-splash-borscht.json','utf8'));
console.log(validateGuess(parseModelJson(d.content)).result.totals);
"
```
