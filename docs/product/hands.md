# Руки

*Контракт рук машини: `heare-native-hands` і `heare-hands`. Мережевий протокол
`/api/executor/*` — у [protocol.md](protocol.md), мультимашинна маршрутизація за
`pid` — у [hands-machines.md](hands-machines.md), межі пакетів —
[../architecture.md](../architecture.md).*

## Що є зараз

- **`heare-native-hands`:** прямі скіли машини — `read_file`, `write_file`,
  `edit_file`, `apply_patch`, `glob`, `list_dir`, `grep`, `git_diff`, `verify`,
  `review`, `run`. Це єдиний шлях кодингу; агентського CLI-рукава більше немає.
- **`heare-hands`:** той самий native hands як один процес; `heare-cli-hands`
  видалений.
- **`review`:** показує повний git-diff карткою; `accept`/`reject`/`rerun`
  обробляє сама частина, без моделі.

## Межі

- Частина імпортує лише `heare.core` і власний пакет.
- Кодинг і верифікація живуть у native hands; мозок лише пропонує тули й
  показує картки.
- Дозволи: native read вільний, write/exec — через brain gate зі scoре
  once/task/session; restricted paths питають завжди.

## Чого більше немає

- `omp`, stdio RPC, `cli_hands.py`, `reach/omp.py`, `reach/agents.py`,
  `reach/runner.py`, `reach/terminal.py`, `heare-cli-hands` і їхні тести.
