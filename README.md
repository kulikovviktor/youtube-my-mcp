# YouTube My MCP

[![CI](https://github.com/kulikovviktor/youtube-my-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/kulikovviktor/youtube-my-mcp/actions/workflows/ci.yml)

Локальный MCP-сервер для авторов YouTube на macOS. Помогает редактировать видео и Shorts из Codex, планировать публикации и проверять, как меняются показатели после правок. Проект использует [YouTube Data API v3](https://developers.google.com/youtube/data) и [YouTube Analytics API](https://developers.google.com/youtube/analytics/reference/reports/query). Это независимый проект.

> Покажи закрытые ролики и расписание на ближайшие две недели по Москве. Для последнего Short предложи три названия с учётом удержания. Пока ничего не меняй.

## Быстрый старт

Понадобятся macOS, Codex, Git и [uv](https://docs.astral.sh/uv/getting-started/installation/). Если uv ещё нет, подойдёт `brew install uv`. Python 3.13 и библиотеки установит uv.

1. В [Google Cloud](https://console.cloud.google.com/auth/overview/personal) создай OAuth-клиент типа **Desktop app**. Для собственного аккаунта подойдёт [Personal mode](https://support.google.com/cloud/answer/15544987?hl=en). Отметь **Use this client for an AI-powered agent**. Скачай JSON.
2. В том же проекте включи [YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com) и [YouTube Analytics API](https://console.cloud.google.com/apis/library/youtubeanalytics.googleapis.com).
3. Создай папку `~/youtube` и положи в неё один файл `client_secret*.json`. Храни его рядом с папкой проекта, за пределами Git.

```sh
mkdir -p ~/youtube
git clone https://github.com/kulikovviktor/youtube-my-mcp.git ~/youtube/youtube-my-mcp
cd ~/youtube/youtube-my-mcp
./setup
```

По умолчанию доступны 12 инструментов чтения и предпросмотра. **Для редактирования** можно сразу запустить `./setup --manage` вместо последней команды. Этот режим добавляет восемь инструментов записи.

4. В браузере выбери нужный аккаунт и канал, проверь права и подтверди доступ. В Codex перезапусти MCP-сервер `youtube` или открой новую сессию. Попроси «Покажи название и адрес подключённого канала YouTube».

Установщик создаёт `.venv`, сохраняет refresh-токен в Связке ключей macOS и добавляет секцию `[mcp_servers.youtube]` в [конфигурацию Codex](https://developers.openai.com/codex/mcp/). Копировать ключи в чат, переменные окружения или TOML не требуется. Повторный запуск в том же режиме использует существующий доступ.

## Сценарии

| Задача | Что доступно |
| --- | --- |
| Видео и Shorts | Название, описание, теги, категория, языки, видимость, встраивание, настройки аудитории и синтетического контента |
| Публикация | Загрузка с диска, планирование, перенос и отмена расписания. Время с часовым поясом, предпросмотр по Москве |
| Обложки | Замена JPEG или PNG для обработанных видео и [Shorts](https://developers.google.com/youtube/data/reference/rest/v3/thumbnails/set) |
| Связанное видео | Проверка канала и видимости цели, ссылка на редактор. Сохранение связи выполняется в [YouTube Studio](https://support.google.com/youtube/answer/14075157?hl=en) |
| Аналитика | Удержание, источники трафика, вовлечённые просмотры, топ видео, сравнение равных периодов до и после изменения |
| Комментарии и плейлисты | Чтение, публикация, ответы, отправка на проверку, создание и редактирование подборок, добавление роликов |

Новые загрузки и плейлисты по умолчанию закрыты. Каждая команда записи сначала доступна в режиме предпросмотра. Для применения нужно передать `confirm=true`. Установщик задаёт в Codex режим подтверждения `writes`. Команд удаления и блокировки пользователей нет.

## Управление

Все команды выполняются в каталоге проекта.

| Команда | Действие |
| --- | --- |
| `./setup` | Установить или переключить на режим чтения |
| `./setup --manage` | Включить редактирование, загрузку и модерацию |
| `./setup --manage --login` | Заново выбрать аккаунт или восстановить доступ для записи |
| `./setup --login` | Повторить вход для чтения |
| `codex mcp get youtube` | Проверить регистрацию |
| `.venv/bin/python check.py --configured` | Проверить запуск через stdio без запросов к YouTube |
| `.venv/bin/python check.py --configured --live` | Проверить на канале только чтение и предпросмотр. Расходует квоту API |
| `./setup --remove` | Убрать управляемую секцию из конфигурации Codex |

Для обновления выполни `git pull --ff-only`, повтори `./setup` с нужным режимом и перезапусти MCP. Переключение режима и удаление регистрации сами по себе не отзывают ранее выданный доступ в Google.

## Документация

- [Сценарии для автора, параметры всех инструментов и ограничения API](docs/usage.md)
- [Хранение данных, разрешения, отзыв доступа и диагностика](SECURITY.md)
- [Разработка, тесты и устройство сервера](CONTRIBUTING.md)
- [История изменений](CHANGELOG.md)
