# Документація heare

Джерело правди — код, `tests/heare` і `docs/product/`. Документ, який
дублює код, старіє першим.

## Живе: `product/`

`product/` — план того, як heare стає мережею тіл, і чесний опис «як зараз».
Почни з [product/README.md](product/README.md) (загальний план) і
[product/next.md](product/next.md) (що робимо далі). Далі — по одному файлу
на тему:

- **мозок і душа** — [brain.md](product/brain.md), [brain-v2.md](product/brain-v2.md),
  [soul.md](product/soul.md), [protocol.md](product/protocol.md);
- **мак і руки** — [mac.md](product/mac.md), [hands.md](product/hands.md),
  [omp.md](product/omp.md) (єдиний агент — omp, RPC), [native-hands.md](product/native-hands.md),
  [hands-infra.md](product/hands-infra.md), [hands-machines.md](product/hands-machines.md),
  [machines.md](product/machines.md);
- **сторінка й поверхні** — [page.md](product/page.md), [panel-screen.md](product/panel-screen.md),
  [features.md](product/features.md), [abilities.md](product/abilities.md),
  [language.md](product/language.md);
- **памʼять і сприйняття** — [memory.md](product/memory.md), [sources.md](product/sources.md),
  [voice-context.md](product/voice-context.md);
- **доставка й надійність** — [delivery.md](product/delivery.md), [clock.md](product/clock.md),
  [observability.md](product/observability.md), [setup.md](product/setup.md),
  [mobile.md](product/mobile.md), [naming.md](product/naming.md).

## Навіщо і як

- `laws.md` — закони, чого код мусить триматись;
- `vision.md` — навіщо це все;
- `engine.md` — контури двигуна (що модель бачить, як вирішується відповідь);
- `architecture.html` — архітектурна мапа 14 розподілів.

## Доставка й розробка

- `deploy.md` — гілки, образи, Coolify, health, відкат, клієнти;
- `server.md`, `develop.md` — heare на Linux і в Docker; роль тіла на іншій
  машині; як зібрати з коду;
- `install-flow.html` — потік встановлення.

## Минуле: `archive/` та історичні документи

Читати заради **чому**, не заради **як зараз**:

- `archive/` — `2026-09-16/` (асистент місячної давнини), `2026-10-18/`
  (додаток, що жив у `src/`; його останній коміт — тег `legacy-app`);
- `plan.md` — план від 12 жовтня 2026;
- `product/audit.md` — аудит 29 жовтня 2026;
- `product/repair.md` — лагодження на часі HTTP-рушія агента (листопад);
- `product/after-the-move.md` — переїзд сервера (3 листопада).

Кожен із них має шапку «історичний документ» — якщо її немає, це поточний
опис, і його треба тримати в злагоді з кодом.
