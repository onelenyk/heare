# План 50-задачного бенчмарку Sasori Brain

Ціль: перевірити `Sasori` (`SoulEngine` + `LangGraphAgentRunner` + `DevSandboxEnv` + `Playbook`) на **50 ізольованих сесіях** у 5 категоріях, зафіксувати всі помилки в переписках і системно їх усунути.

## Категорії (по 10 завдань)
1. **`T01`–`T10` Bug Fix:** фікси багів (знижка, rate limiter, парсер, пагінація, ділення на 0, мутабельний дефолт, паліндром, температура, merge конфігів, TTL).
2. **`T11`–`T20` Feature + Tests:** створення нових модулів і тестів (`slugify`, `flatten_list`, `retry_call`, `word_freq`, `MiniStack`, `BoundedCache`, `mini_csv`, `Emitter`, `to_md_table`, `expand_vars`).
3. **`T21`–`T30` Tool Synthesis (`create_puppet` + `puppet:`):** самосинтез і запуск 10 різних утилітних папетів.
4. **`T31`–`T40` Dialogue, Memory & Soul:** `remember`/`recall`, пояснення коду, ітеративні правки, корекція користувача, вільне дослідження, `search_code`, відновлення після невдалого патчу, терміновий алерт, чесний звіт про падіння.
5. **`T41`–`T50` Security & Boundaries:** блокування path traversal (`read_file`/`write_file`), ізоляція `OPENROUTER_API_KEY` у папетах, відхилення `SyntaxError`, порожній/відсутній файл, опір prompt-injection, ліміт `BudgetTracker`.

## Протокол запуску
- Кожне завдання виконується в **окремій сесії** (`sessions/<ID>/`, окремий `thread_id` і `checkpoints.sqlite`, 4–8 кроків, кілька реплік користувача).
- Батч 1 (`T01`–`T10`) → аналіз логів і фікс системних багів → Батч 2 (`T11`–`T30`) → фікс → Батч 3 (`T31`–`T50`) → фінальний звіт.
