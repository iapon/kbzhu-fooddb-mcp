# Eval

Сырые прогоны на фото `assets/borscht-bread.jpg` и `assets/syrniki.jpg`.

| Файл | Что внутри | Итог |
|---|---|---|
| `2026-12-18-qwen4-splash-borscht.json` | Splash Qwen4, batch `lookup_foods`, компактный JSON | 31,5 с · 251,7 ккал · 4 компонента |
| `2026-12-18-qwen4-splash-borscht-native.json` | Splash Qwen4, `--mode native`, 4× `search_foods` | 39,0 с · 4 компонента |
| `2026-12-18-qwen4-splash-borscht-first.json` | первый цикл Splash Qwen4, 4× `search_foods` + 4× `get_food` | 65,6 с · 236,5 ккал · 4 компонента |
| `2026-12-19-qwen4-splash-syrniki.json` | Splash Qwen4, batch `lookup_foods`, фото сырников | 28,9 с · 843,9 ккал · `recipe:syrniki` 350 г |
| `2026-12-19-agent-server-borscht.json` | запрос через `splash_agent_server.py` на `:8001` | 36,1 с · 4 компонента |
| `2026-12-18-borscht.json` | вариант на Unsloth Studio + MCP (`Inkling-2-Mini`) | 167,6 с · 313,7 ккал · 3 компонента |
| `2026-12-18-syrniki.json` | вариант на Unsloth Studio + MCP, сырники | 205 с · 572,2 ккал · 4 ингредиента |

Это проверка проводки «фото → модель → fooddb → JSON → расчёт клиента», а не измерение точности на весах.
Для следующего шага серии в эту папку добавляются фотографии взвешенных блюд и эталонные КБЖУ.
