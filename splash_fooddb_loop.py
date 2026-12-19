#!/usr/bin/env python3
"""Optimized Splash Qwen4 + fooddb loop: compact output, optional batch lookup tool."""
import argparse
import base64
import json
import mimetypes
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TAIL = (
    "Не выдумывай числа. Если в результатах инструмента есть позиция с records[0], начинающимся с user: "
    "(user_catalog: true), предпочитай её: это продукт из личного каталога пользователя. Для такой позиции "
    "fooddb_id = null, fooddb_name = name, source = records[0]. "
    "Ответь ТОЛЬКО компактным валидным JSON в одну строку, без пробелов, переносов "
    "и markdown, числа округляй до 2 знаков: "
    '{"dish":string,"components":[{"name":string,"fooddb_id":number|null,"fooddb_name":string,'
    '"grams":number,"kcal_100":number,"protein_100":number,"fat_100":number,"carbs_100":number,'
    '"source":string}],"confidence":"high|medium|low","notes":string}. '
    "source — records[0] из результата, например recipe:borscht или user:food-id."
)

SYSTEM_NATIVE = (
    "Ты помощник дневника питания. Определи по фото блюдо и все видимые компоненты с примерной граммовкой "
    "(основное блюдо, сметана, зелень, хлеб, добавки). Для каждого компонента вызови search_foods(q=..., limit=1): "
    "в ответе уже есть КБЖУ на 100 г и records, get_food не нужен. " + TAIL
)
SYSTEM_BATCH = (
    "Ты помощник дневника питания. Определи по фото блюдо и все видимые компоненты с примерной граммовкой "
    "(основное блюдо, сметана, зелень, хлеб, добавки). Вызови один раз lookup_foods(names=[...]) со списком "
    "всех компонентов: инструмент вернёт КБЖУ на 100 г и records для каждого. " + TAIL
)

SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_foods",
        "description": "Search foods and dishes by name in the local fooddb catalog. Returns product ids, names, records and per-100g KBZHU.",
        "parameters": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Food name to search for, e.g. borscht or sour cream"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 1},
            },
            "required": ["q"],
        },
    },
}
BATCH_TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_foods",
        "description": "Look up several foods at once in the local fooddb catalog. Returns product ids, names, records and per-100g KBZHU for each name.",
        "parameters": {
            "type": "object",
            "properties": {
                "names": {"type": "array", "items": {"type": "string"}, "description": "Food names, e.g. [\"borscht\",\"sour cream\"]"},
            },
            "required": ["names"],
        },
    },
}


def fooddb_get(path, params=None):
    url = "http://127.0.0.1:8010" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read().decode())


def compact_product(item):
    per = item.get("per_100") or {}

    def val(key):
        x = per.get(key)
        return x.get("value") if isinstance(x, dict) else None

    carbs = val("CHOAVL")
    if carbs is None:
        carbs = val("CHOCDF")
    name = item.get("name") or {}
    serving = item.get("serving_g") or {}
    return {
        "product_id": item.get("id"),
        "name": name.get("value"),
        "records": (item.get("records") or [])[:2],
        "kcal_100": val("ENERC_KCAL"),
        "protein_100": val("PROCNT"),
        "fat_100": val("FAT"),
        "carbs_100": carbs,
        "serving_g": serving.get("value") if isinstance(serving, dict) else None,
    }


def search_one(q):
    limit = 1
    data = fooddb_get("/v1/foods", {"q": q, "limit": limit})
    items = [compact_product(x) for x in data.get("items", [])]
    return items[0] if items else None


def norm_name(value):
    text = str(value or "").lower().replace("ё", "е").strip()
    return " ".join(text.split())


def compact_user_food(food):
    if not isinstance(food, dict):
        return None
    fid = str(food.get("id") or "").strip()
    name = str(food.get("name") or "").strip()
    if not fid or not name:
        return None
    def num(key):
        try:
            return float(food.get(key) or 0)
        except (TypeError, ValueError):
            return 0.0
    return {
        "product_id": None,
        "user_id": fid,
        "name": name,
        "records": [f"user:{fid}"],
        "kcal_100": num("kcal_100"),
        "protein_100": num("protein_100"),
        "fat_100": num("fat_100"),
        "carbs_100": num("carb_100"),
        "serving_g": None,
        "user_catalog": True,
    }


def match_user_foods(query, user_foods, limit=3):
    q = norm_name(query)
    if not q or not user_foods:
        return []
    scored = []
    for raw in user_foods:
        item = compact_user_food(raw)
        if not item:
            continue
        name = norm_name(item["name"])
        if q == name:
            score = 0
        elif q in name or name in q:
            score = 1
        else:
            continue
        scored.append((score, len(name), item["user_id"], item))
    scored.sort(key=lambda x: (x[0], x[1], x[2]))
    seen = set()
    out = []
    for _, _, uid, item in scored:
        if uid in seen:
            continue
        seen.add(uid)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def lookup_items(q, user_foods=None):
    items = match_user_foods(q, user_foods or [])
    food = search_one(q)
    if food:
        items.append(food)
    return items


def exec_tool(name, args, user_foods=None):
    if name == "search_foods":
        q = str(args.get("q", "")).strip()
        return {"items": lookup_items(q, user_foods)}
    if name == "lookup_foods":
        names = args.get("names") or []
        if isinstance(names, str):
            names = [names]
        names = [str(n) for n in names]
        with ThreadPoolExecutor(max_workers=max(1, len(names))) as pool:
            results = list(pool.map(lambda q: lookup_items(q, user_foods), names))
        flat = [item for group in results for item in group]
        return {"items": flat}
    return {"error": f"unknown tool {name}"}


def chat(payload, timeout=180):
    req = urllib.request.Request(
        "http://127.0.0.1:8000/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode()[:1200]}") from None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--mode", choices=["native", "batch"], default="batch")
    ap.add_argument("--model", default="unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M")
    ap.add_argument("--max-tokens", type=int, default=1200)
    ap.add_argument("--max-rounds", type=int, default=6)
    ap.add_argument("--reasoning", default="none")
    ap.add_argument("--user-foods", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    user_foods = []
    if args.user_foods:
        user_foods = json.loads(Path(args.user_foods).read_text())

    img = Path(args.image)
    b64 = base64.b64encode(img.read_bytes()).decode()
    mime = mimetypes.guess_type(img.name)[0] or "image/jpeg"
    system = SYSTEM_BATCH if args.mode == "batch" else SYSTEM_NATIVE
    tools = [BATCH_TOOL] if args.mode == "batch" else [SEARCH_TOOL]
    messages = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Что на фото? Найди компоненты в fooddb и верни JSON с КБЖУ на 100 г и граммами."},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        },
    ]
    started = time.time()
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    rounds = []
    final_content = ""
    for rnd in range(args.max_rounds):
        payload = {
            "model": args.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "max_tokens": args.max_tokens,
            "temperature": 0.1,
            "reasoning_effort": args.reasoning,
            "stream": False,
        }
        t0 = time.time()
        data = chat(payload)
        dt = time.time() - t0
        u = data.get("usage") or {}
        for k in ("prompt_tokens", "completion_tokens"):
            usage[k] += int(u.get(k) or 0)
        msg = data["choices"][0]["message"]
        calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""
        rounds.append({
            "round": rnd + 1,
            "seconds": round(dt, 1),
            "prompt_tokens": u.get("prompt_tokens"),
            "completion_tokens": u.get("completion_tokens"),
            "tool_calls": len(calls),
            "content_chars": len(content),
        })
        print(f"round {rnd + 1}: {dt:.1f}s, {len(calls)} tool call(s), {u.get('completion_tokens')} out tokens, content={content[:80]!r}", file=sys.stderr)
        if not calls:
            final_content = content
            break
        messages.append({"role": "assistant", "content": content or None, "tool_calls": calls})
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name")
            raw_args = fn.get("arguments") or "{}"
            try:
                tool_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                tool_args = {"_raw": raw_args}
            print(f"  call {name} {tool_args}", file=sys.stderr)
            result = exec_tool(name, tool_args, user_foods)
            print(f"    result: {json.dumps(result, ensure_ascii=False)[:260]}", file=sys.stderr)
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "content": json.dumps(result, ensure_ascii=False, separators=(",", ":")),
            })
    elapsed = time.time() - started
    try:
        result = json.loads(final_content)
    except json.JSONDecodeError:
        print("Model did not return valid JSON:\n" + final_content, file=sys.stderr)
        result = None
    if result:
        totals = {"grams": 0.0, "kcal": 0.0, "protein": 0.0, "fat": 0.0, "carbs": 0.0}
        print(f"dish: {result.get('dish')}  (confidence: {result.get('confidence')})")
        for item in result.get("components", []):
            grams = float(item.get("grams") or 0)
            row = {k: float(item.get(k + "_100") or 0) * grams / 100 for k in ("kcal", "protein", "fat", "carbs")}
            row["grams"] = grams
            for k in totals:
                totals[k] += row[k]
            print(
                f"- {item.get('name')}  {grams:g} g  id={item.get('fooddb_id')}  "
                f"source={item.get('source')}  {row['kcal']:.1f} kcal"
            )
        print(
            "TOTAL  {grams:.0f} g  {kcal:.1f} kcal  P {protein:.1f} g  F {fat:.1f} g  C {carbs:.1f} g".format(**totals)
        )
    print(f"elapsed: {elapsed:.1f} s  usage: {usage}  final_chars: {len(final_content)}")
    if args.out:
        Path(args.out).write_text(
            json.dumps(
                {
                    "elapsed_s": round(elapsed, 1),
                    "usage": usage,
                    "rounds": rounds,
                    "content": final_content,
                    "result": result,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0 if result else 1


if __name__ == "__main__":
    raise SystemExit(main())
