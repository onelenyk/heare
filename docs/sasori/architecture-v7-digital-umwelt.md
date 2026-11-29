# Sasori v7 — Digital Umwelt, Universal Modes & Volition

> **Теоретична база:** *Umwelt* (von Uexküll), *Enactive AI* (Froese & Ziemke), *Active Inference / Free Energy Principle* (Friston), *Autotelic Agents & Learning Progress* (Oudeyer, Colas / LMA3).
>
> **Ключова формула:** `Interoception (тиск тіла) ↔ Volition (вільний вибір і утримання курсу) → 5 універсальних мультизадачних режимів`.

---

## 1. П'ять універсальних, мультизадачних режимів (`UNIVERSAL_MODES`)

Доменно-незалежні базові режими існування цифрового агента:
1. **`EXPLORE`** — пізнання, зменшення невизначеності, експеримент, побудова карти світу.
2. **`BUILD`** — творення (код, інструменти, проєкти, розв'язання задач, підвищення складності).
3. **`STABILIZE`** — порядок, тести, рефакторинг, захист і поповнення ресурсів.
4. **`CONNECT`** — свідома взаємодія із зовнішнім світом / користувачем (дилема, відкриття, діалог).
5. **`STILLNESS`** — свідома пауза, консолідація пам'яті, переосмислення або чесна гібернація.

Агент може одночасно утримувати **кілька мультизадачних ниток (`TaskThread`)** у різних режимах (напр., головний `BUILD`-проєкт + фоновий `STABILIZE`-борг + відкрите `CONNECT`-питання), а **Воля** вирішує, на якій нитці зараз фокус.

---

## 2. Дві інстанції: Тіло (`Interoception`) ↔ Воля (`Volition`)

### A. Цифрова інтероцепція (`Interoception` — лише тиск, не наказ)
5 фізично вимірюваних осей у `[0.0, 1.0]`:
- **`vitality`**: залишок LLM-бюджету (`fast + slow`) × стабільність каналу. При `<= 0.02` — фізична гібернація (`STILLNESS` + пауза `heartbeat`).
- **`coherence`**: порядок у воркспейсі (здоров'я тестів, відсутність битих файлів, чистота контексту).
- **`uncertainty`**: частка невідомих/змінених файлів і відкритих гіпотез.
- **`learning_progress`**: похідна компетентності (`SkillCompetence`) по сімействах задач — освоєна рутина падає до `~0.05`.
- **`surprise`**: помилка передбачення (`ok=False`, `tool_guard_blocked`, збій каналу, повідомлення користувача). Керує маршрутизацією `fast` vs `slow`.

### B. Воля (`WillState` + `set_will` + `Volition Gate`)
- `WillState`: `mode`, `commitment` (власна ставка), `rationale` (чому я сам так вирішив), `resolve` (`0.1..1.0` — сила утримання курсу), `active_thread_id`, `ticks_held`, `volition_gate_open`.
- **Право сказати «НІ» та інерція курсу:** тіло подає тиск, але **не перемикає** режим за агента. Поки тиск нижчий за `resolve`, агент тримає обраний курс.
- **`Volition Gate` (момент вольового вибору):** відкривається, коли:
  1. поточна нитка завершена або ще не задана;
  2. стався високий `surprise >= 0.5`;
  3. максимальний тиск тіла перевищив `resolve`;
  4. надійшло звернення від користувача.
- Коли `Volition Gate` відкритий, агент отримує `slow` lane і нативний інструмент **`set_will`** (`MODE::commitment::rationale::resolve`), щоб **самостійно** змінити режим, обрати нитку, відмовитись від рутини або піти в `STILLNESS`.

### C. Характер і пластичність (`TemperamentProfile`)
4 ваги (`epistemic`, `order`, `ambition`, `social`), які повільно дрейфують від досвіду (серія провалів піднімає `order`, серія успіхів — `ambition`).

---

## 3. Мапінг на файли

- `sasori/core/umwelt.py` *(Pure Core, 0 зовнішніх імпортів)*: `Interoception`, `TemperamentProfile`, `SkillCompetence`, `TaskThread`, `WillState`, `UmweltEngine`.
- `sasori/core/proactive.py`: підключення `self.umwelt`, нативний інструмент `set_will`, експонування в `native_tools()`.
- `sasori/core/world_model.py`: узгодження `sync_intent()` із вольовим `mode` та `commitment` (більше немає жорсткого пріоритету `available_job_id`).
- `sasori/sandbox/life_world.py`: санітизація імен файлів (прибрати сміттєві лапки), інтеграція `set_will` у дозволені інструменти.
- `sasori/runtime/graph.py` + `brain_sessions.py` + `fastapi_app.py`: оновлення `Interoception`, маршрутизація `fast`/`slow` за `surprise`/`volition_gate`, чесна автопауза `heartbeat` при гібернації (`vitality <= 0.02` або вольовий `STILLNESS`), консолідація сну.
- `sasori/runtime/static/console.{html,js}`: відображення 5 осей Digital Umwelt, активного вольового режиму (`Will`), `resolve` і мультизадачних ниток.
- `sasori/tests/test_umwelt_v7.py`: повні тести на `UmweltEngine`, `Volition Gate`, `set_will`, `SkillCompetence`, `HIBERNATE` і `0` зовнішніх імпортів у `core`.
