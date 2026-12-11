# heare на сервері

Мозок — пам'ять і розмова — може жити не на маку, а на Linux-машині, що
завжди ввімкнена, або в Docker. Мікрофон йому не потрібен: голос і руки
лишаються на маку й під'єднуються до мозку як частини.

*Стан 15 листопада 2026: сервер — один контейнер у Coolify
(`docker/server.Dockerfile`: мозок, наглядач, нативні руки), гілки
`main`/`develop`, деплой і відкат — [deploy.md](deploy.md). `install.sh`
лишився для Linux-тіла й старої systemd-схеми; `docker/brain.Dockerfile` —
мінімальний образ лише з мозком для тих, кому так треба.*

## Linux

```bash
curl -sSL https://raw.githubusercontent.com/onelenyk/heare/v0.9.29/install.sh | sh -s -- --role server --from https://github.com/onelenyk/heare/releases/download/v0.9.29 --version 0.9.29
```

У v0.3.0 канонічна назва ролі — `brain`; `server` лишається аліасом.
Реліз v0.3.0 вийшов до перевірки сум коліс: він ставиться з локальних
коліс (`--from ./dist`), а не з URL. Наступні релізи кладуть суми коліс у
`SHA256SUMS.txt`.

Що робить:
- ставить [uv](https://docs.astral.sh/uv/), якщо його немає;
- звіряє кожне колесо з URL із `SHA256SUMS.txt` релізу;
- кладе кожну частину, яку ця система вміє запускати, в окреме середовище
  (спершу в тимчасове дерево, потім міняє місцями; попереднє лишається
  в `~/.local/share/uv/heare-tool-previous`);
- тримає мозок і наглядача живими через systemd.

Які частини працюють — перемикач на сторінці налаштування,
<http://127.0.0.1:9791>. На сервері до неї дістаєшся тунелем:
`ssh -L 9791:127.0.0.1:9791 user@server`. Пульт — на
<http://127.0.0.1:9790/>.

Інші ролі:
- `--role all` — мозок і частини на цій Linux-машині (типово там);
- `--role body --url URL --code CODE` — ця машина лише з частинами,
  спарена з мозком деінде (код — зі сторінки того мозку);
- `--parts voice,sources,hands,native-hands` — увімкнути частини одразу;
- `--no-service` — нічого не запускати.

На Mac `install.sh` не ставить нічого: він відмовляється й посилає до
застосунку `heare.app` (`make live` у робочій копії). Один наглядач на
Mac — той, що його тримає застосунок; launchd-копія запускала б кожну
частину двічі.

Без системного сховища ключів (на сервері) ключі лежать у
`~/.heare/machine/keys.json` з правами 0600. Ключі приходять із
`HEARE_DEEPSEEK_KEY`/`HEARE_GROQ_KEY` або з `--keys-file`, не з
командного рядка.

**Оновити (systemd-машина):** запусти ту саму команду з новим номером
версії. **Сервер-контейнер оновлюється інакше** — новим тегом образу
(Coolify), не `install.sh` усередині.

**Копія:** `heare-brain backup` і `heare-brain restore ФАЙЛ`. Якщо в
`~/.heare/settings/config.toml` названо `backup_external_dir`, копія також
лягає в ту теку (див. [deploy.md](deploy.md#8-дані-ключі-копії)).

**Видалити:**

```bash
systemctl --user disable --now heare-brain heare-keeper
rm ~/.config/systemd/user/heare-*.service
uv tool list | grep '^heare' | cut -d' ' -f1 | xargs -n1 uv tool uninstall
```

Усе, що heare пам'ятає, — у `~/.heare`. Видали теку, щоб забути все.

## Docker

Два образи:

- **серверний** — `docker/server.Dockerfile`: мозок, наглядач, нативні руки,
  сторінка; його тягне Coolify (див. [deploy.md](deploy.md));
- **лише мозок** — `docker/brain.Dockerfile`: core/reach/memory/brain, для
  мінімального запуску.

`docker/compose.yaml` збирає серверний образ: стан у томі, ключі зі змінних
середовища, healthcheck `/health`; порт типово `127.0.0.1:9790`,
`HEARE_BIND` і `HEARE_PORT` міняють це. Усередині
контейнера мозок слухає `0.0.0.0`, бо інакше опублікований порт не дійде;
назовні це нічого не відкриває, поки `HEARE_BIND` не змінено. HTTPS немає:
якщо він потрібен, став TLS-проксі перед мозком.

```bash
DEEPSEEK_API_KEY=… docker compose -f docker/compose.yaml up -d --build
docker compose -f docker/compose.yaml exec brain heare-brain code   # код для браузера або тіла
```

У контейнері наглядач не ставить оновлень (`HEARE_NO_SELF_UPDATE=1`): новий
реліз — це новий образ, а не `install.sh` усередині.

`heare-brain code` дає 8-символьний одноразовий код (5 хв) для `/api/pair`:
браузер обмінює його на HttpOnly cookie, тіло — на токен машини, далі кожна
частина отримує свій токен у стукові. Майстер-ключ лишається на машині мозку.

Більше — у [docker/](../docker/).

## Застосунок мака

Застосунок вбудовує лише локальний мозок: `Config.brainBase` —
`http://127.0.0.1:<api_port>`. Якщо ця машина — тіло (`role = body`, `url`
заданий), «Відкрити heare» відкриває `url` у типовому браузері, а не сторінку
у вікні; мозок деінде в застосунок не вбудовується.
