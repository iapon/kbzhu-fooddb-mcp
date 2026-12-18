#!/usr/bin/env python3
"""Photo -> local Unsloth vision model (MCP fooddb) -> JSON with KBZHU.

Uses only the Python standard library. The API key is read from the environment
or a file and is never printed.

Example:
  export UNSLOTH_API_KEY=sk-unsloth-...
  export UNSLOTH_MCP_SERVER_ID=7d0d9514aa8540e6
  python3 experiment.py --image assets/borscht-bread.jpg
"""
import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SYSTEM_PROMPT = (
    "Ты помощник дневника питания. Определи по фото блюдо и компоненты с примерной граммовкой. "
    "Для каждого компонента вызови fooddb: search_foods(q=..., limit=1), затем get_food(product_id=...), "
    "чтобы взять КБЖУ на 100 г. Не выдумывай числа. Ответь ТОЛЬКО JSON без markdown: "
    '{"dish":string,"components":[{"name":string,"fooddb_id":number|null,"fooddb_name":string,'
    '"grams":number,"kcal_100":number,"protein_100":number,"fat_100":number,"carbs_100":number,'
    '"source":string}],"confidence":"high|medium|low","notes":string}. '
    "source — records[0] из fooddb, например recipe:borscht."
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="path to a JPEG/PNG/WebP photo")
    parser.add_argument("--base-url", default=os.environ.get("UNSLOTH_URL", "http://127.0.0.1:8888"))
    parser.add_argument("--api-key", default=os.environ.get("UNSLOTH_API_KEY", ""))
    parser.add_argument("--api-key-file", default=os.environ.get("UNSLOTH_API_KEY_FILE", ""))
    parser.add_argument("--model", default=os.environ.get("UNSLOTH_MODEL", "unsloth/Inkling-2-Mini-GGUF"))
    parser.add_argument("--mcp-server-id", default=os.environ.get("UNSLOTH_MCP_SERVER_ID", ""))
    parser.add_argument("--max-tokens", type=int, default=900)
    parser.add_argument("--timeout", type=int, default=300, help="request timeout in seconds")
    parser.add_argument("--system-prompt-file", default="", help="optional override for the system prompt")
    parser.add_argument("--user-prompt", default="Что на фото? Найди компоненты в fooddb и верни JSON с КБЖУ на 100 г и граммами.")
    parser.add_argument("--out", default="", help="optional path to save the raw JSON response")
    args = parser.parse_args()
    system_prompt = Path(args.system_prompt_file).read_text().strip() if args.system_prompt_file else SYSTEM_PROMPT

    key = args.api_key.strip()
    if not key and args.api_key_file:
        key = Path(args.api_key_file).read_text().strip()
    if not key:
        print("error: set UNSLOTH_API_KEY, --api-key, or --api-key-file", file=sys.stderr)
        return 2
    if not args.mcp_server_id:
        print("error: set UNSLOTH_MCP_SERVER_ID or --mcp-server-id (from Unsloth Connectors)", file=sys.stderr)
        return 2

    img = Path(args.image)
    mime = mimetypes.guess_type(img.name)[0] or "image/jpeg"
    b64 = base64.b64encode(img.read_bytes()).decode()
    body = {
        "model": args.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": args.user_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            },
        ],
        "mcp_enabled": True,
        "mcp_server_ids": [args.mcp_server_id],
        "enable_tools": False,
        "tool_choice": "auto",
        "max_tokens": args.max_tokens,
        "temperature": 0.1,
        "reasoning_effort": "none",
        "stream": False,
    }
    req = urllib.request.Request(
        args.base_url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        method="POST",
    )
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode()[:1000]}", file=sys.stderr)
        return 1
    elapsed = time.time() - started

    content = data["choices"][0]["message"]["content"]
    try:
        result = json.loads(content)
    except json.JSONDecodeError:
        print("Model did not return valid JSON:\n" + content, file=sys.stderr)
        return 1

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
    print(f"elapsed: {elapsed:.1f} s  usage: {data.get('usage', {})}")

    if args.out:
        Path(args.out).write_text(
            json.dumps(
                {
                    "elapsed_s": round(elapsed, 1),
                    "usage": data.get("usage"),
                    "content": content,
                    "result": result,
                    "totals": {k: round(v, 2) for k, v in totals.items()},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
