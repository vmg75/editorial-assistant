# Редакционный помощник

Помощник готовит владельцу сайта подборку до трёх новостей и выпускает материалы на выбранных площадках после согласования. Разработка ведётся в Codex.

Доступен Telegram-бот для ручного поиска через Яндекс или Google через SerpApi, отбора, предпросмотра, правок и согласования. Для запуска нужны настройки Telegram, выбранного поиска и моделей. [Сценарий и запуск бота](docs/project/Telegram-бот.md).

Из актуального черновика можно обновить исследовательскую справку и повторить редакторскую проверку; текущая дата Москвы подставляется в запросы исследователя и проверяющего автоматически.

Команды `/news`, `/experts` и `/popular` собирают международные карточки на русском. Google News подключается через SerpApi, авторские публикации берутся из открытых RSS-лент, российские упоминания проверяются через Яндекс. [Настройка международного поиска](docs/project/Telegram-бот.md#международный-поиск).

Установка на `tw` и обновление из локальной ветки `main` выполняются командой `bash deploy/deploy.sh`. [Развёртывание, проверка и откат](docs/project/Развёртывание.md). Для Codex доступен [проектный skill установки](.agents/skills/editorial-assistant-install/SKILL.md).

Для локальной проверки формата выпуска и настроек каналов нужен Python 3. Внешние зависимости не требуются.

```sh
python3 -m editorial_assistant.validate examples/telegram.json
python3 -m editorial_assistant.validate examples/telegram-and-site.json
python3 -m editorial_assistant.validate examples/two-telegram-channels.json --channels examples/channels-expanded.json
```

Реестр `config/channels.json` задаёт каналы по идентификатору, типу и названию. Наборы `presets` определяют кнопки выбора: например, Telegram или Telegram + сайт. Для второго канала того же типа добавь запись в `channels`, включи её в нужный набор и подготовь отдельный результат по идентификатору канала. Схему выпуска менять не требуется. Типы `telegram` и `site` проверяются по своим правилам. Для площадки нового типа потребуется поддержка её формата и способа доставки.

Выпуск не содержит статуса отправки. Согласование, попытки и квитанции доставки будут храниться отдельно по версии выпуска и каналу.

Состав модулей, оркестрация и цикл правок описаны в [структуре кода](<docs/project/Структура кода.md>). Проверка конфигурации моделей проходит локально, без подключения провайдеров.

```sh
python3 -m editorial_assistant.configure examples/models.json
python3 -m unittest discover -s tests -v
```

Дерево Voice показывает общий голос, правила форматов и дополнения каналов из реестра.

```sh
python3 -m editorial_assistant.configure voice
python3 -m editorial_assistant.configure voice --channels examples/channels.json --editorial examples/editorial
```

Configure также показывает отдельный запрос автора или проверяющего для выбранного канала. [Профили Voice и предпросмотр](docs/project/Telegram-бот.md#редакционный-профиль).

Размеры иллюстраций каналов и наборов можно увидеть и изменить через Configure.

```sh
python3 -m editorial_assistant.configure image
python3 -m editorial_assistant.configure image --channel telegram_main --size 1080x1350
```

Для Telegram задано 1080×1350 (4:5). Настройки передаются в API генератора. [Профили изображений](docs/project/Telegram-бот.md#размер-изображений).

Для браузерного адаптера Playwright устанавливается отдельно в активном виртуальном окружении.

```sh
python -m pip install 'playwright>=1.48'
python -m playwright install chromium
```

Устройство сервиса, варианты сбора новостей и порядок реализации описаны в [архитектуре проекта](docs/project/Архитектура.md).

Для продолжения открой эту папку в Codex и напиши «продолжи». Текущая задача и условия её готовности описаны в [передаче](docs/project/Передача.md).
