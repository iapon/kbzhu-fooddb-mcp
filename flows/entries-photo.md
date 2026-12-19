# Фото в дневнике: схема и сценарий

Референс к третьей части серии. Снимок сжимается на клиенте до 768 px JPEG
(`photo.js`, ~130 КБ), затем уходит в медиатеку дневника. Оригинал не
загружается. Приватность здесь не усложняем: `upload_file` без `private`,
медиатека отдаёт обычный `url`, запись видна на всех устройствах пользователя.

## Схема

- `meal-photo` — группа фото для одного приёма пищи:
  `owner` (связь с `member`), `client_uuid` (строка, ключ идемпотентности),
  `date`, `meal`, `dish`, `file` (связь с `media`).
- `entry` — добавляется поле `photo` (связь с `meal-photo`, необязательное).
  Остальные поля не меняются; существующие записи без фото валидны.

## 1. Загрузка фото: `POST /api/entries/photo`

Маршрут:

```json
{
  "path": "/api/entries/photo",
  "methods": ["POST"],
  "cache": { "defaultTtl": 0 },
  "membersOnly": true,
  "loginPath": "/login",
  "accept_files": true,
  "file_mode": "explicit"
}
```

Порядок узлов:

1. **Проверка полей и файла.** `client_uuid`, `date`, `meal` не пустые;
   `form.file` в режиме `explicit` приходит как
   `{pending:true, token, name, mime_type, file_size}`. Пропускаем только
   `image/jpeg` и `file_size <= 307200` (300 КБ). Иначе `respond_json`
   400 `PHOTO_INVALID` / 413 `PHOTO_TOO_LARGE` до сохранения байтов.
2. **Проверка идемпотентности.** GraphQL-запрос:
   `mealPhotos(where: {client_uuid: {eq: $uuid}, owner: {eq: $member}}, limit: 1) { id file { id url } }`.
   Если строка уже есть, сразу `respond_json`
   `{"ok":true,"photo_id":"…","photo_url":"…"}`. Повтор после обрыва связи
   не создаёт второй файл, а `pending`-часть запроса просто не сохраняется.
3. **Сохранение сжатого файла в медиатеку.**

   ```json
   {"action_type": "upload_file",
    "config": {"field": "file", "result_key": "saved_photo"}}
   ```

   Без `private`: платформа кладёт JPEG в обычную медиатеку и учитывает
   байты в квоте. `results.saved_photo` = `{id, url, name, mime_type, file_size, type}`.
4. **Создание группы.**

   ```graphql
   mutation ($owner: ID!, $uuid: String!, $date: String, $meal: String,
             $dish: String, $file: ID!) {
     createMealPhoto(input: {
       owner: $owner, client_uuid: $uuid, date: $date, meal: $meal,
       dish: $dish, file: $file
     }) { id file { id url } }
   }
   ```

   `owner` берётся из `$member` (сессия), клиент его не присылает.
5. **Ответ:** `{"ok":true,"photo_id": results.created_photo.id,
   "photo_url": results.created_photo.file.url}`.

`file_mode: "explicit"` и `upload_file` требуют синхронного сценария с
`respond_json` — это выполнено.

## 2. Сохранение записей: `POST /api/entries/save`

Существующий сценарий не меняет контракт полей, кроме необязательного
`photo_id`. Перед upsert сценарий проверяет, что `meal-photo` с этим id
принадлежит `$member`; затем передаёт связь в `createEntry`/`updateEntry`.
Клиент шлёт `photo_id` для всех компонентов одной тарелки, поэтому в дневнике
они группируются по одной группе `meal-photo`.

## 3. Удаление снимка: `POST /api/entries/photo/delete`

Принимает `client_uuid` (или `photo_id`), membersOnly. Ищет `meal-photo` по
`owner` + ключу, удаляет строку `meal-photo` и связанный файл медиатеки
(`deleteMedia` / штатное удаление медиа). Ссылка на снимок перестаёт работать,
место в квоте возвращается. Клиент ставит эту задачу в очередь, когда удалена
последняя запись группы `photo_key`.

## Клиентская очередь

`photo.js` уже содержит `buildPhotoUploadForm`, `uploadDiaryPhoto` и
`enqueuePhotoUpload`. Задача `photo_upload` кладётся в IndexedDB-очередь
раньше `entry_save`; после успеха `photo_id` сохраняется в
`meta['photo_tmp:' + photo_key]`, а `entry_save` подставляет его в payload.
При 429 клиент ждёт `retry_after`, при 5xx повторяет позже, при 4xx снимает
задачу и оставляет локальный снимок в `photos`.
