# Документація heare

Джерело правди — код, `tests/heare`, [architecture.md](architecture.md) і `docs/product/`. Документ, який дублює код, старіє першим.

## Стале: ядро та архітектура

Канонічний опис системи, кордонів, операційних процесів і сталих контрактів підсистем.

### Ядро, принципи та експлуатація

- [architecture.md](architecture.md) — канонічний опис сталого ядра, визначень, шарів і меж між пакунками;
- [vision.md](vision.md) — навіщо це все;
- [laws.md](laws.md) — закони, чого код мусить триматись;
- [deploy.md](deploy.md) — гілки, образи, Coolify, health, відкат, клієнти;
- [server.md](server.md) — heare на Linux і в Docker, роль тіла на іншій машині;
- [develop.md](develop.md) — як зібрати й запускати з коду;
- [architecture.html](architecture.html) — архітектурна мапа розподілів;
- [install-flow.html](install-flow.html) — потік встановлення.

### Сталі контракти підсистем (`product/`)

- **огляд** — [product/README.md](product/README.md) (загальний план системи й карта кроків), [product/naming.md](product/naming.md) (словник heare);
- **мозок і протокол** — [product/protocol.md](product/protocol.md), [product/brain.md](product/brain.md), [product/memory.md](product/memory.md), [product/language.md](product/language.md);
- **тіла, машини і руки** — [product/mac.md](product/mac.md), [product/machines.md](product/machines.md), [product/hands.md](product/hands.md);
- **поверхні та сприйняття** — [product/page.md](product/page.md), [product/panel-screen.md](product/panel-screen.md), [product/features.md](product/features.md), [product/sources.md](product/sources.md), [product/voice-context.md](product/voice-context.md);
- **плагіни й розширення** — [product/plugin-kernel.md](product/plugin-kernel.md) (ядро, плагіни, скіли, канали, процеси, саморозширення агента).

## У процесі: активні плани та треки

Поточні плани змін і активні інженерні треки в `product/`:

- [product/next.md](product/next.md) — що робимо далі (підсумок і пріоритети);
- [product/brain-v2.md](product/brain-v2.md) — нове когнітивне ядро для `heare-brain`;
- [product/observability.md](product/observability.md) — журнал системи й простежуваність подій;
- [product/delivery.md](product/delivery.md) — доставка, оновлення та релізний потік;
- [product/hands-machines.md](product/hands-machines.md) — руки на багатьох машинах;
- [product/mobile.md](product/mobile.md) — телефон і годинник (KMP);
- [prototype/PLAN.md](../prototype/PLAN.md) — план компактного ядра й ізоляції фіч; [prototype/AUDIT.md](../prototype/AUDIT.md) — аудит plugin-kernel (межі, LOC, залишкові прогалини).

## Архів та історія (не підтримуються)

Читати заради **чому**, не заради **як зараз** — документи нижче заморожені і не оновлюються під код:

- `archive/` — історичні знімки та завершені етапи:
  - `archive/history/` — зрізи жовтня–листопада (зокрема `engine.md`, `plan.md`, `soul.md`, `audit.md`, `clock.md`, `setup.md`, `repair.md`, `after-the-move.md`, `abilities.md`, `hands-infra.md`, `native-hands.md`, `page-redesign/`);
  - `archive/2026-09-16/` — ранній асистент місячної давнини;
  - `archive/2026-10-18/` — попередній додаток із `src/` (останній коміт — тег `legacy-app`).

Кожен історичний файл у `archive/history/` має шапку «Історичний документ» (або є завершеним планом перебудови, як `page-redesign/`). Усе поза `archive/` — поточна документація, яку слід тримати в злагоді з кодом.

