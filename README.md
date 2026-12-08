# httpbin-gateway

Асинхронний шлюз на FastAPI і httpx перед [httpbin](https://httpbin.org): чотири ендпоінти, адреса upstream задається змінною оточення. Шлюз тримає таймаути, повторює запит там, де це безпечно, пише JSON-логи з request-id і закриває з'єднання з upstream, коли клієнт обриває стрім.

Python 3.12, FastAPI, httpx, Pydantic v2, structlog, stamina. Залежності зафіксовані в `pyproject.toml` (точні версії) і `uv.lock` (весь граф з хешами).

## Запуск

```bash
docker compose up --build
```

Compose піднімає шлюз на http://localhost:8000 і локальний httpbin. Swagger UI доступний на http://localhost:8000/docs.

Upstream і порт можна змінити без правок у файлах:

```bash
UPSTREAM_URL=https://httpbin.org GATEWAY_PORT=9000 docker compose up --build
```

## Ендпоінти

### `GET /get`

Передає query-параметри в `{UPSTREAM}/get` і повертає відповідь httpbin із полем `"patched": true`.

```bash
curl -s "http://localhost:8000/get?foo=bar&foo=baz"
```

```json
{"args":{"foo":["bar","baz"]},"headers":{"Accept":"application/json","Accept-Encoding":"gzip, deflate","Connection":"keep-alive","Host":"httpbin:8080","User-Agent":"httpbin-gateway/1.0.0"},"origin":"172.21.0.1","url":"http://httpbin:8080/get?foo=bar&foo=baz","patched":true}
```

### `POST /post`

Приймає JSON-об'єкт, пересилає його в `{UPSTREAM}/post` і повертає поля `form` та `origin`.

```bash
curl -s http://localhost:8000/post \
  -H 'Content-Type: application/json' \
  -d '{"name": "Ada", "age": 36, "tags": ["math", "code"]}'
```

```json
{"form":{"age":"36","name":"Ada","tags":"[\"math\",\"code\"]"},"origin":"172.21.0.1"}
```

httpbin заповнює `form` лише для form-encoded тіла, тому шлюз надсилає об'єкт як `application/x-www-form-urlencoded`. Рядки йдуть як є, усе інше (числа, `true`/`false`, `null`, масиви, об'єкти) йде компактним JSON. Чому так, пояснено в [DECISIONS.md](DECISIONS.md). Якщо тіло не є JSON-об'єктом або містить число, якого немає в JSON (`1e400` стає нескінченністю), шлюз відповідає 422; якщо `Content-Type` не JSON, то 415; якщо тіло більше 1 МіБ, то 413.

### `GET /html`

Бере `{UPSTREAM}/html`, замінює кожне окреме слово `so` на `#so#` і віддає `text/html; charset=utf-8`. Слова на кшталт `also` чи `soul`, а також розмітка (теги, атрибути, коментарі, `<script>`, `<style>`) не змінюються.

```bash
curl -s http://localhost:8000/html | grep -o '.\{14\}#so#.\{10\}'
```

```text
is heart. And #so# it was.—M
given in; and #so# it came t
trance to it; #so# that alwa
 nursery; and #so#, to stout
```

### `GET /stream/{n}`

Потоково проксує `{UPSTREAM}/stream-bytes/{n}`: кожен чанк іде клієнту одразу, як тільки прийшов від upstream. Необов'язкові `seed` (відтворювані байти) і `chunk_size` передаються в httpbin.

```bash
curl -sN http://localhost:8000/stream/1024 -o bytes.bin
curl -sN "http://localhost:8000/stream/64?seed=42&chunk_size=16" | xxd | head -2
```

```text
00000000: 390c 8c7d 7247 342c d810 0f2f 6f77 0d65  9..}rG4,.../ow.e
00000010: d670 e58e 0351 d8ae 8e4f 6eac 342f c231  .p...Q...On.4/.1
```

### `GET /healthz`

Liveness-проба для Docker. Upstream вона не викликає.

## Помилки

На збій upstream шлюз не відповідає 500. Недоступний upstream дає 502, як і upstream, що відповів помилкою чи незрозумілим тілом; таймаут дає 504, зайнятий пул з'єднань 503. Усі помилки шлюзу, зокрема 404, 405, 413, 415 і 422, приходять у форматі `application/problem+json` (RFC 9457) з `request_id`.

```bash
docker compose stop httpbin
curl -s http://localhost:8000/get
docker compose start httpbin
```

```json
{"type":"about:blank","title":"Bad Gateway","status":502,"detail":"Upstream connection failed.","code":"upstream_unavailable","request_id":"9bd2d4bb12b14165a95bc2c3b9447f11"}
```

## Request ID і логи

Шлюз приймає `X-Request-ID` від клієнта (до 128 символів `A-Z a-z 0-9 . _ : -`) або генерує свій, передає його в upstream разом з `X-Forwarded-For` і повертає у відповіді.

```bash
curl -si -H 'X-Request-ID: my-trace-1' http://localhost:8000/get | grep -i x-request-id
docker compose logs -f gateway
```

Логи пишуться в stdout у JSON, по одному рядку на подію, разом із власними логами uvicorn. Події запиту мають `request_id`: access-лог, повтори запитів до upstream і результат стріму (`stream.completed`, `stream.client_disconnected`, `stream.upstream_failed`, `stream.failed`). Для читабельного виводу локально є `LOG_FORMAT=console`.

## Тести й перевірки

Потрібен [uv](https://docs.astral.sh/uv/):

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

Без uv (pip 25.1+):

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e . --group dev
pytest
```

Upstream у тестах замоканий через `httpx.MockTransport`, а сам шлюз запускається на справжньому uvicorn на випадковому порту. Тести покривають:

- усі чотири ендпоінти, включно з межами слова `so` і перетворенням JSON у поля форми;
- відмови `/post` (422, 415, 413) у форматі problem+json;
- недоступний upstream (порт, на якому ніхто не слухає) для звичайного запиту і для стріму: 502;
- таймаут, загальний дедлайн, помилку upstream і невалідну відповідь: 504 або 502, але не 500;
- політику retry: GET повторюється, POST після відповіді upstream не повторюється, POST з невстановленим з'єднанням повторюється;
- стрімінг: клієнт отримує перший чанк, поки upstream ще не закінчив;
- розрив з'єднання клієнтом: читання з upstream зупиняється, з'єднання закривається;
- обрив upstream посеред тіла: клієнт отримує помилку читання через незавершений chunked-потік;
- зупинку сервера посеред стріму: у лог іде `stream.failed`;
- прокидання `X-Request-ID` і `X-Forwarded-For` (зокрема з кількох рядків заголовка) в upstream;
- генерацію `/openapi.json`.

CI (GitHub Actions) має два паралельні джоби: один запускає ruff, mypy і pytest, другий піднімає `docker compose` і викликає кожен ендпоінт через curl.

## Запуск без Docker

```bash
uv sync
UPSTREAM_URL=https://httpbin.org LOG_FORMAT=console uv run httpbin-gateway
```

## Налаштування

Усі змінні необов'язкові. Compose передає `UPSTREAM_URL`, `LOG_LEVEL`, `LOG_FORMAT` і `GATEWAY_PORT` (порт на хості); решту можна додати в `environment` сервісу `gateway`.

| Змінна | За замовчуванням | Що задає |
|---|---|---|
| `UPSTREAM_URL` | `http://httpbin:8080` | базова адреса httpbin (сервіс із compose) |
| `UPSTREAM_CONNECT_TIMEOUT` | `3` | секунди на встановлення з'єднання |
| `UPSTREAM_READ_TIMEOUT` | `10` | максимальна пауза між двома читаннями, у стрімі теж |
| `UPSTREAM_WRITE_TIMEOUT` | `10` | секунди на відправку тіла |
| `UPSTREAM_POOL_TIMEOUT` | `2` | очікування вільного з'єднання в пулі |
| `UPSTREAM_DEADLINE` | `15` | жорстка межа одного виклику разом з retry; у стрімі діє до отримання заголовків |
| `UPSTREAM_MAX_ATTEMPTS` | `3` | спроб на виклик, включно з першою |
| `UPSTREAM_MAX_CONNECTIONS` | `100` | розмір пулу з'єднань |
| `UPSTREAM_MAX_KEEPALIVE` | `20` | скільки keep-alive з'єднань тримати |
| `MAX_REQUEST_BODY` | `1048576` | максимальний розмір тіла запиту, байти |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `LOG_FORMAT` | `json` | `json` або `console` |
| `LISTEN_HOST` | `127.0.0.1` | у Docker-образі `0.0.0.0` |
| `LISTEN_PORT` | `8000` | порт шлюзу |

## Структура

```text
src/httpbin_gateway/
  main.py        фабрика застосунку; lifespan з одним httpx.AsyncClient на процес
  routes.py      чотири ендпоінти і /healthz
  upstream.py    клієнт до httpbin: таймаути, retry, мапінг помилок
  streaming.py   потокова відповідь, яка завжди закриває upstream
  middleware.py  request-id, X-Forwarded-For, access-лог
  limits.py      ліміт розміру тіла (413 як problem+json)
  errors.py      помилки шлюзу та їхні обробники (RFC 9457)
  transform.py   so → #so#, JSON-об'єкт → поля форми
  schemas.py     Pydantic-моделі відповідей
  config.py      налаштування з env (pydantic-settings)
  logs.py        structlog: JSON-логи, включно з uvicorn
  __main__.py    точка входу httpbin-gateway (uvicorn з потрібними опціями)
tests/           pytest: справжній uvicorn, замоканий upstream
```
