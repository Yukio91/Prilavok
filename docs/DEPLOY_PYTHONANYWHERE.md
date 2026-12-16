# Деплой на PythonAnywhere

«Прилавок» запускается на PythonAnywhere как ASGI-сайт (beta): uvicorn
слушает Unix-сокет хостинга. SQLite лежит на постоянном диске в каталоге
проекта, поэтому партия переживает перезапуск сайта.

## 1. Код и окружение

В Bash-консоли PythonAnywhere:

```bash
cd ~
git clone <URL репозитория> Prilavok
cd Prilavok
mkvirtualenv prilavok --python=python3.12
pip install -r requirements.txt
pip install --upgrade pythonanywhere
```

Если на аккаунте нет Python 3.12, используйте `python3.10`: код рассчитан
на 3.10+. Команда `pip install pythonanywhere` ставит CLI `pa`, которым
создаётся ASGI-сайт; API-токен в консоли PythonAnywhere уже доступен.

## 2. Создание сайта

```bash
pa website create \
  --domain USERNAME.pythonanywhere.com \
  --command '/home/USERNAME/.virtualenvs/prilavok/bin/uvicorn --app-dir /home/USERNAME/Prilavok --uds ${DOMAIN_SOCKET} app.main:app'
```

- `--app-dir` указывает на корень репозитория, чтобы импортировался пакет
  `app`.
- `${DOMAIN_SOCKET}` подставляет хостинг; uvicorn слушает Unix-сокет.
- На EU-аккаунтах домен выглядит как `USERNAME.eu.pythonanywhere.com`.
- ASGI-сайт в beta не появляется в веб-интерфейсе «Web»: им управляют
  через `pa website get` и `pa website reload`.

## 3. Проверка

```bash
pa website get --domain USERNAME.pythonanywhere.com
curl -s https://USERNAME.pythonanywhere.com/health
```

Ожидается `{"status":"ok"}`. Если сайт отвечает 404 первые секунды после
создания, обновите страницу.

## 4. Обновление

```bash
cd ~/Prilavok
git pull
pa website reload --domain USERNAME.pythonanywhere.com
```

## 5. Логи и данные

- Логи: `/var/log/USERNAME.pythonanywhere.com.{access,error,server}.log`.
- База: `~/Prilavok/data/prilavok.db` (переопределяется `APP_DB_PATH`).
  При старте сайта создаётся и наполняется демо-партия.
- Перенос партии между устройствами: страница `/state` (экспорт и импорт
  JSON).
- Статика: в ASGI-режиме отдельные mapping'и не поддерживаются, FastAPI
  сам отдаёт `/static` из `app/static`.

## Ограничения

- ASGI на PythonAnywhere — экспериментальная функция: команды и интерфейс
  могут меняться.
- Один процесс и одна партия; на бесплатном плане сайт может засыпать.
