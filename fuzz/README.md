# Фаззинг Ppaaaaa

Цели Atheris для кода, который разбирает внешний ввод. Сервер и база не
нужны: цели вызывают конкретные функции, но настройки Django поднимаются,
потому что модули импортируют модели.

- `target_frame.py` - `_frame_dimensions` и `_encode_frame`: заголовок PNG,
  base64 и декодирование кадра через Pillow. Неожиданное исключение, кроме
  `ExportError`, - находка.
- `target_layers.py` - `layers.read` с поддельным request: JSON слоёв,
  размеры и перекодирование ячеек.
- `target_sound.py` - `sound.read_upload` с одним загруженным WAV: JSON
  звуковой дорожки, типы и длительности через mutagen.

## Linux и macOS

Atheris ставится в то же окружение, что и зависимости проекта.

```sh
cd fuzz
python -m pip install atheris
python make_seeds.py
python target_frame.py corpus-frame -atheris_runs=100000
python target_layers.py corpus-layers -atheris_runs=100000
python target_sound.py corpus-sound -atheris_runs=100000
```

`-atheris_runs` ограничивает число прогонов; без него фаззер работает до
первой находки. Начальные входы создаёт `make_seeds.py`, они попадают в
`corpus-*`, а найденные - в `crash-*` и `timeout-*` в каталоге `fuzz/`.
Корпуса и артефакты в `.gitignore`.

## Windows

Atheris поддерживает только Linux и macOS, поэтому здесь доступен
`replay.py`: он прогоняет фиксированные входы без покрытия и проверяет, что
цели запускаются и штатно отклоняют мусор.

```sh
cd fuzz
python replay.py
```

Полноценный прогон на Windows - в Docker Desktop. Из корня Ppaaaaa:

```sh
docker build -t pppaaaaa-fuzz -f fuzz/Dockerfile .
docker run --rm -v "${PWD}:/src" -w /src pppaaaaa-fuzz python fuzz/make_seeds.py
docker run --rm -v "${PWD}:/src" -w /src pppaaaaa-fuzz python fuzz/target_frame.py fuzz/corpus-frame -atheris_runs=100000
```

Образ собирается из `requirements-dev.txt` плюс Atheris; исходники
подключаются при запуске, поэтому пересобирать после правок не нужно.
Цели не проверяют, что успешно разобранный вход разобран верно: для этого
есть тесты Django. Нативная часть Pillow и mutagen не инструментируется,
поэтому покрытие там видно только по обёрткам проекта.
