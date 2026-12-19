/* photo.js — клиентский модуль фото-сценария «КБЖУ Дневник».
 *
 * Подключается из app.js рядом с db.js/api.js:
 *   const photo = await import(__sib('photo.js'));
 *
 * Что делает модуль:
 *   1) хранит настройки локального агента (endpoint, token, model) в localStorage;
 *   2) сжимает снимок до 768 px по длинной стороне (JPEG);
 *   3) отправляет фото локальному агенту (OpenAI-compatible /v1/chat/completions);
 *   4) разбирает и проверяет JSON, пересчитывает КБЖУ по граммам;
 *   5) сохраняет снимок в IndexedDB (`photos`) и создаёт записи дневника;
 *   6) ставит сжатый JPEG в очередь `photo_upload` для медиатеки дневника.
 *
 * Сырой ответ модели в дневник не попадает: сохраняются только проверенные
 * компоненты, граммы, посчитанные КБЖУ и сам сжатый снимок тарелки.
 */

export const PHOTO_SETTINGS_KEY = 'kbzhu-photo-model';
export const MAX_SIDE = 768;
export const JPEG_QUALITY = 0.82;
export const MAX_PHOTO_UPLOAD_BYTES = 300 * 1024;

export const PHOTO_SYSTEM_PROMPT =
  'Ты помощник дневника питания. Определи по фото блюдо и все видимые компоненты ' +
  'с примерной граммовкой (основное блюдо, сметана, зелень, хлеб, добавки). ' +
  'Вызови один раз lookup_foods(names=[...]) со списком всех компонентов: ' +
  'инструмент вернёт КБЖУ на 100 г и records для каждого. Не выдумывай числа. ' +
  'Если среди результатов есть позиция с records[0], начинающимся с user: ' +
  '(user_catalog: true), предпочитай её: это продукт из личного каталога пользователя. ' +
  'Для такой позиции fooddb_id = null, fooddb_name = name, source = records[0]. ' +
  'Ответь ТОЛЬКО компактным валидным JSON в одну строку, без пробелов, переносов ' +
  'и markdown, числа округляй до 2 знаков: ' +
  '{"dish":string,"components":[{"name":string,"fooddb_id":number|null,' +
  '"fooddb_name":string,"grams":number,"kcal_100":number,"protein_100":number,' +
  '"fat_100":number,"carbs_100":number,"source":string}],' +
  '"confidence":"high|medium|low","notes":string}. ' +
  'source — records[0] из результата, например recipe:borscht или user:food-id.';

const USER_PROMPT =
  'Что на фото? Найди компоненты в fooddb и верни JSON с КБЖУ на 100 г и граммами.';

const DEFAULT_SETTINGS = { endpoint: '', token: '', model: 'Qwen4-35B-A3B' };

const round1 = (n) => Math.round(Number(n) * 10) / 10;

/* Компактный список локального каталога для агента: публичные продукты и
 * личные блюда пользователя из IndexedDB `foods`. Агент проверяет его раньше
 * fooddb, поэтому «Бабушкин борщ» из каталога выигрывает у общего рецепта. */
export function collectCatalogFoods(foods, limit = 500) {
  const out = [];
  const seen = new Set();
  for (const f of Array.isArray(foods) ? foods : []) {
    const id = String(f?.id ?? '').trim();
    const name = String(f?.name ?? '').trim();
    if (!id || !name || seen.has(id)) continue;
    seen.add(id);
    out.push({
      id,
      name,
      kcal_100: Number(f.kcal_100) || 0,
      protein_100: Number(f.protein_100) || 0,
      fat_100: Number(f.fat_100) || 0,
      carb_100: Number(f.carb_100) || 0,
    });
    if (out.length >= limit) break;
  }
  return out;
}

export function uuid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

export function normalizeBaseUrl(endpoint) {
  return String(endpoint || '').trim().replace(/\/+$/, '');
}

export function loadPhotoSettings() {
  try {
    const raw = globalThis.localStorage?.getItem(PHOTO_SETTINGS_KEY);
    if (!raw) return { ...DEFAULT_SETTINGS };
    const parsed = JSON.parse(raw);
    return {
      endpoint: normalizeBaseUrl(parsed.endpoint),
      token: String(parsed.token || ''),
      model: String(parsed.model || DEFAULT_SETTINGS.model),
    };
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

export function savePhotoSettings(settings) {
  const clean = {
    endpoint: normalizeBaseUrl(settings.endpoint),
    token: String(settings.token || ''),
    model: String(settings.model || DEFAULT_SETTINGS.model),
  };
  globalThis.localStorage?.setItem(PHOTO_SETTINGS_KEY, JSON.stringify(clean));
  return clean;
}

function authHeaders(settings) {
  const headers = { 'Content-Type': 'application/json' };
  if (settings.token) headers.Authorization = `Bearer ${settings.token}`;
  return headers;
}

/* Проверка без фото: список моделей и /health локального агента. */
export async function checkPhotoConnection(settings, timeoutMs = 8000) {
  const base = normalizeBaseUrl(settings.endpoint);
  if (!base) return { ok: false, error: 'ENDPOINT_EMPTY' };
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const headers = settings.token ? { Authorization: `Bearer ${settings.token}` } : {};
    const resp = await fetch(`${base}/v1/models`, { headers, signal: ctrl.signal });
    if (!resp.ok) {
      const detail = await resp.text().catch(() => '');
      return { ok: false, status: resp.status, error: detail || `HTTP ${resp.status}` };
    }
    const data = await resp.json();
    const models = (data?.data || []).map((m) => m.id).filter(Boolean);
    const modelOk = !settings.model || !models.length || models.includes(settings.model);
    return { ok: modelOk, models, error: modelOk ? null : 'MODEL_NOT_FOUND' };
  } catch (err) {
    return { ok: false, error: err?.name === 'AbortError' ? 'TIMEOUT' : 'UNREACHABLE' };
  } finally {
    clearTimeout(timer);
  }
}

/* Сжатие фото до maxSide по длинной стороне и перевод в JPEG data URL. */
export async function resizePhoto(file, maxSide = MAX_SIDE, quality = JPEG_QUALITY) {
  if (!file || !String(file.type || '').startsWith('image/')) {
    throw new Error('NOT_AN_IMAGE');
  }
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
  const width = Math.max(1, Math.round(bitmap.width * scale));
  const height = Math.max(1, Math.round(bitmap.height * scale));
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(bitmap, 0, 0, width, height);
  bitmap.close?.();
  const blob = await new Promise((resolve, reject) => {
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('JPEG_ENCODE_FAILED'))), 'image/jpeg', quality);
  });
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error || new Error('FILE_READ_FAILED'));
    reader.readAsDataURL(blob);
  });
  return { blob, dataUrl, width, height, bytes: blob.size };
}

/* Достаём JSON из ответа модели: убираем markdown-обёртку и текст вокруг. */
export function parseModelJson(content) {
  if (typeof content !== 'string' || !content.trim()) return null;
  let text = content.trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/i, '').trim();
  const start = text.indexOf('{');
  const end = text.lastIndexOf('}');
  if (start >= 0 && end > start) text = text.slice(start, end + 1);
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function finiteNonNegative(value) {
  const n = Number(value);
  return Number.isFinite(n) && n >= 0;
}

/* Проверка ответа модели и пересчёт КБЖУ по граммам на клиенте. */
export function validateGuess(raw) {
  const errors = [];
  if (!raw || typeof raw !== 'object') return { ok: false, errors: ['NOT_OBJECT'], result: null };
  const list = raw.components;
  if (!Array.isArray(list) || !list.length) return { ok: false, errors: ['NO_COMPONENTS'], result: null };

  const components = [];
  for (let i = 0; i < list.length; i += 1) {
    const c = list[i] || {};
    const name = String(c.name || '').trim();
    const grams = Number(c.grams);
    if (!name) errors.push(`component[${i}].name`);
    if (!Number.isFinite(grams) || grams <= 0) errors.push(`component[${i}].grams`);
    for (const key of ['kcal_100', 'protein_100', 'fat_100', 'carbs_100']) {
      if (!finiteNonNegative(c[key])) errors.push(`component[${i}].${key}`);
    }
    if (errors.length) continue;
    const source = String(c.source || '');
    const isUserFood = source.startsWith('user:');
    const fooddbId = c.fooddb_id == null ? null : Number(c.fooddb_id);
    const unmatched = !isUserFood && (!Number.isInteger(fooddbId) || fooddbId <= 0);
    const row = {
      name,
      fooddb_id: isUserFood ? null : (unmatched ? null : fooddbId),
      fooddb_name: String(c.fooddb_name || ''),
      source,
      grams,
      kcal_100: Number(c.kcal_100),
      protein_100: Number(c.protein_100),
      fat_100: Number(c.fat_100),
      carbs_100: Number(c.carbs_100),
      kcal: round1((Number(c.kcal_100) * grams) / 100),
      protein: round1((Number(c.protein_100) * grams) / 100),
      fat: round1((Number(c.fat_100) * grams) / 100),
      carb: round1((Number(c.carbs_100) * grams) / 100),
      unmatched,
    };
    components.push(row);
  }
  if (errors.length) return { ok: false, errors, result: null };

  const sum = (key, field) => components.reduce((acc, c) => acc + (Number(c[field]) * c.grams) / 100, 0);
  const result = {
    dish: String(raw.dish || '').trim(),
    components,
    totals: {
      kcal: round1(sum('kcal', 'kcal_100')),
      protein: round1(sum('protein', 'protein_100')),
      fat: round1(sum('fat', 'fat_100')),
      carb: round1(sum('carb', 'carbs_100')),
    },
    confidence: ['high', 'medium', 'low'].includes(raw.confidence) ? raw.confidence : 'low',
    notes: String(raw.notes || ''),
  };
  return { ok: true, errors: [], canSave: components.every((c) => !c.unmatched), result };
}

/* Запрос к локальному агенту: фото + системный промпт, ответ — JSON модели. */
export async function recognizePhoto({ dataUrl, settings, timeoutMs = 120000, catalogFoods = [] }) {
  const base = normalizeBaseUrl(settings.endpoint);
  if (!base) throw new Error('ENDPOINT_EMPTY');
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const resp = await fetch(`${base}/v1/chat/completions`, {
      method: 'POST',
      headers: authHeaders(settings),
      signal: ctrl.signal,
      body: JSON.stringify({
        model: settings.model || DEFAULT_SETTINGS.model,
        messages: [
          { role: 'system', content: PHOTO_SYSTEM_PROMPT },
          {
            role: 'user',
            content: [
              { type: 'text', text: USER_PROMPT },
              { type: 'image_url', image_url: { url: dataUrl } },
            ],
          },
        ],
        temperature: 0.1,
        max_tokens: 1200,
        reasoning_effort: 'none',
        stream: false,
        user_foods: Array.isArray(catalogFoods) ? catalogFoods : [],
      }),
    });
    if (!resp.ok) {
      const detail = await resp.text().catch(() => '');
      throw new Error(`MODEL_HTTP_${resp.status}${detail ? `: ${detail.slice(0, 200)}` : ''}`);
    }
    const data = await resp.json();
    const content = data?.choices?.[0]?.message?.content || '';
    const parsed = parseModelJson(content);
    if (!parsed) return { ok: false, errors: ['NOT_JSON'], raw: content, result: null };
    return validateGuess(parsed);
  } catch (err) {
    if (err?.name === 'AbortError') throw new Error('MODEL_TIMEOUT');
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

/* Записи дневника для подтверждённых компонентов. photo_key остаётся
 * локальным: entryPayload() в app.js его на сервер не отправляет. */
export function buildPhotoEntries(result, { date, meal, photoKey }) {
  return result.components.map((c) => ({
    client_uuid: uuid(),
    date,
    meal,
    name: c.name,
    grams: round1(c.grams),
    kcal: c.kcal,
    protein: c.protein,
    fat: c.fat,
    carb: c.carb,
    ...(c.source.startsWith('user:') && c.source.length > 5 ? { food_id: c.source.slice(5) } : {}),
    photo_key: photoKey,
    dirty: true,
  }));
}

/* Сохраняем снимок в IndexedDB (`photos`), записи через app.addEntry().
 * photoKey становится client_uuid группы фото; его же использует очередь
 * photo_upload, чтобы загрузить сжатый JPEG в медиатеку дневника. */
export async function savePhotoResult({ result, photoBlob, date, meal, db, addEntry }) {
  if (!result?.components?.length) throw new Error('EMPTY_RESULT');
  const photoKey = `photo:${uuid()}`;
  await db.putPhoto({ key: photoKey, blob: photoBlob, dish: result.dish, created_at: Date.now() });
  const entries = buildPhotoEntries(result, { date, meal, photoKey });
  for (const entry of entries) await addEntry(entry);
  return { photoKey, entries };
}

/* Форма для сценария POST /api/entries/photo: файл + ключ группы и метаданные. */
export function buildPhotoUploadForm({ blob, photoKey, date, meal, dish }) {
  if (!(blob instanceof Blob)) throw new Error('PHOTO_BLOB_REQUIRED');
  if (blob.size > MAX_PHOTO_UPLOAD_BYTES) throw new Error('PHOTO_TOO_LARGE');
  const form = new FormData();
  const file = typeof File === 'function'
    ? new File([blob], 'photo.jpg', { type: 'image/jpeg' })
    : blob;
  form.append('file', file, 'photo.jpg');
  form.append('client_uuid', photoKey);
  form.append('date', date);
  form.append('meal', meal);
  form.append('dish', dish || '');
  return form;
}

/* Загрузка сжатого снимка в медиатеку дневника. */
export async function uploadDiaryPhoto({ blob, photoKey, date, meal, dish }) {
  const form = buildPhotoUploadForm({ blob, photoKey, date, meal, dish });
  const resp = await fetch('/api/entries/photo', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
    body: form,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || !data.ok) {
    const err = new Error(data.error || `PHOTO_UPLOAD_${resp.status}`);
    err.status = resp.status;
    err.retryAfter = data.retry_after || 0;
    throw err;
  }
  return { photoId: data.photo_id, photoUrl: data.photo_url };
}

/* Постановка задачи в существующую IndexedDB-очередь приложения. */
export async function enqueuePhotoUpload({ db, photoKey, date, meal, dish }) {
  await db.enqueue({ kind: 'photo_upload', payload: { photo_key: photoKey, date, meal, dish } });
}

/* Группировка строк приёма пищи по снимку: фото и сумма kcal идут рядом. */
export function groupEntriesByPhoto(rows) {
  const groups = new Map();
  for (const entry of rows) {
    const key = entry.photo_key || `single:${entry.client_uuid}`;
    if (!groups.has(key)) groups.set(key, { photoKey: entry.photo_key || null, entries: [], kcal: 0 });
    const g = groups.get(key);
    g.entries.push(entry);
    g.kcal = round1(g.kcal + Number(entry.kcal || 0));
  }
  return [...groups.values()];
}
