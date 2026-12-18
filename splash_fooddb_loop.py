#!/usr/bin/env python3
"""Photo -> Splash Qwen4 vision + client-side fooddb tools -> JSON."""
import argparse
import base64
import json
import mimetypes
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SYSTEM_PROMPT = (
    "Ты помощник дневника питания. Определи по фото блюдо и все видимые компоненты с примерной граммовкой "
    "(основное блюдо, сметана, зелень, хлеб, добавки). Для каждого компонента вызови fooddb: "
    "search_foods(q=..., limit=1), затем get_food(product_id=...), чтобы взять КБЖУ на 100 г. "
    "Не выдумывай числа. Ответь ТОЛЬКО JSON без markdown: "
    '{"dish":string,"components":[{"name":string,"fooddb_id":number|null,"fooddb_name":string,'
    '"grams":number,"kcal_100":number,"protein_100":number,"fat_100":number,"carbs_100":number,'
    '"source":string}],"confidence":"high|medium|low","notes":string}. '
    "source — records[0] из fooddb, например recipe:borscht."
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_foods",
            "description": "Search foods and dishes by name in the local fooddb catalog. Returns product ids, names and record ids.",
            "parameters": {
                "type": "object",
                "properties": {
                    "q": {"type": "string", "description": "Food name to search for, e.g. borscht or sour cream"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 1},
                },
                "required": ["q"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_food",
            "description": "Get a food product's per-100g KBZHU values (kcal, protein, fat, carbs) by product_id from search_foods.",
            "parameters": {
                "type": "object",
                "properties": {"product_id": {"type": "integer"}},
                "required": ["product_id"],
            },
        },
    },
]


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
        "records": (item.get("records") or [])[:3],
        "kcal_100": val("ENERC_KCAL"),
        "protein_100": val("PROCNT"),
        "fat_100": val("FAT"),
        "carbs_100": carbs,
        "serving_g": serving.get("value") if isinstance(serving, dict) else None,
    }


def exec_tool(name, args):
    if name == "search_foods":
        q = str(args.get("q", "")).strip()
        limit = int(args.get("limit") or 1)
        data = fooddb_get("/v1/foods", {"q": q, "limit": max(1, min(limit, 10))})
        items = [compact_product(x) for x in data.get("items", [])]
        return {"items": items}
    if name == "get_food":
        pid = int(args["product_id"])
        item = fooddb_get(f"/v1/foods/{pid}")
        return compact_product(item)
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
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode()[:1000]}") from None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--model", default="unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M")
    ap.add_argument("--max-tokens", type=int, default=1500)
    ap.add_argument("--max-rounds", type=int, default=8)
    ap.add_argument("--reasoning", default="none")
    ap.add_argument("--out", default="")
    ap.add_argument("--print-messages", action="store_true")
    args = ap.parse_args()

    img = Path(args.image)
    b64 = base64.b64encode(img.read_bytes()).decode()
    mime = mimetypes.guess_type(img.name)[0] or "image/jpeg"
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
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
    final_content = ""
    for rnd in range(args.max_rounds):
        payload = {
            "model": args.model,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "max_tokens": args.max_tokens,
            "temperature": 0.1,
            "reasoning_effort": args.reasoning,
            "stream": False,
        }
        data = chat(payload)
        u = data.get("usage") or {}
        for k in ("prompt_tokens", "completion_tokens"):
            usage[k] += int(u.get(k) or 0)
        msg = data["choices"][0]["message"]
        calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""
        print(f"round {rnd + 1}: {len(calls)} tool call(s), content={content[:120]!r}", file=sys.stderr)
        if not calls:
            final_content = content
            break
        assistant = {"role": "assistant", "content": content or None, "tool_calls": calls}
        messages.append(assistant)
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name")
            raw_args = fn.get("arguments") or "{}"
            try:
                tool_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                tool_args = {"_raw": raw_args}
            print(f"  call {name} {tool_args}", file=sys.stderr)
            result = exec_tool(name, tool_args)
            print(f"    result: {json.dumps(result, ensure_ascii=False)[:350]}", file=sys.stderr)
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "content": json.dumps(result, ensure_ascii=False),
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
    print(f"elapsed: {elapsed:.1f} s  usage: {usage}")
    if args.out:
        Path(args.out).write_text(
            json.dumps(
                {
                    "elapsed_s": round(elapsed, 1),
                    "usage": usage,
                    "content": final_content,
                    "result": result,
                    "messages": messages if args.print_messages else None,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0 if result else 1


if __name__ == "__main__":
    raise SystemExit(main())
