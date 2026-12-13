# 08 · Protocolo y cambios en el core

Contrato entre consola y core para esta entrega. **Versión del protocolo sigue siendo 1**: las adiciones son
comandos/eventos nuevos y campos opcionales; consola y core se publican juntos (el core sirve la consola).
El parser es **estricto** (rechaza campos desconocidos): cada comando nuevo se declara en
`_COMMAND_FIELDS` y se valida en `parse_console_command` como los demás.

## Comandos nuevos (consola → core)

| Comando | Campos | Fase permitida | Respuesta |
|---|---|---|---|
| `models.request` | — | cualquiera | evento `models` (al que pide) |
| `models.save` | `stt`, `llm`, `assistant` (objeto o `null`), `confirm_remote?` (bool) | **no live** | `models` a **todas** las consolas (primero a la que guarda) |
| `models.reset` | — | **no live** | `models` a todas |
| `models.check` | `draft?` = `{stt?, llm?, assistant?}` | cualquiera | evento `models.check` cuando termina (tarea de fondo) |
| `profile.delete` | `profile_id` | no live **o** perfil distinto al de la sesión viva | `profiles` a todas |
| `profile.preview` | `context` (mismo esquema que `profile.save`) | cualquiera | evento `preamble` (al que pide) |
| `notes.clear` | — | **no live** | evento `notes` vacío a todas (ver abajo) |

Reglas comunes: `models.save`/`models.reset` responden `bad_request` si `[server] models_editable = false`, y
`bad_transition` si hay sesión viva. Los ids siguen pasando `_require_identifier`.

### `models.save` / `draft` — forma de cada espacio

```json
{"type":"models.save",
 "stt":{"backend":"whispercpp","base_url":"http://127.0.0.1:8081"},
 "llm":{"backend":"openai","base_url":"http://127.0.0.1:8080","model":"local","temperature":0.3,"context_tokens":16384},
 "assistant":null,
 "confirm_remote":false}
```

- `stt`: `backend` ∈ `fake|whisper|whispercpp`; `base_url` (solo `whispercpp`); `model`, `device`,
  `compute_type` (solo `whisper`). `language` **no** se acepta (lo fija cada perfil).
- `llm` / `assistant`: `backend` ∈ `fake|openai`; `base_url`, `model` (no vacío), `temperature` (0–2),
  `api_key` (**omitido = conservar**, `""` = quitar, texto = reemplazar), `context_tokens` (entero > 0, solo `llm`).
- `assistant: null` = usar el modelo de pistas (sin sección `[assistant]`). Un objeto = sobrescribe sobre `[llm]`
  (la fusión ya existe: `core/main.py: assistant_config`, `ASSISTANT_KEYS`).
- `base_url` debe ser `http(s)://host[:puerto][/]`; sin credenciales en la URL. Validación en el parser **y** en el core.
- Si algún espacio resulta `remote` (06, "Seguridad") y `confirm_remote` no es `true` ⇒ `bad_request`.

## Eventos nuevos y cambios (core → consola)

```json
{"type":"models","editable":true,"overlay":"none","context_tokens":16384,"profile_budget_chars":29536,
 "stt":{"backend":"whispercpp","base_url":"http://127.0.0.1:8081","locality":"local","source":"toml"},
 "llm":{"backend":"openai","base_url":"http://127.0.0.1:8080","model":"local","temperature":0.3,"api_key_set":false,"locality":"local","source":"toml"},
 "assistant":null}
```
- `overlay`: `"none"` (sin overlay) | `"active"` | `"off"` (`models_overlay = false`). `source` por espacio:
  `"default" | "toml" | "overlay"`. **Nunca** se incluye `api_key`, solo `api_key_set`.
- `profile_budget_chars` = `context_tokens × 4 − memory_notes_chars − memory_literal_cap_chars` (**estimación**:
  4 caracteres por token; ver 05). Si el resultado ≤ 0, enviar `0` y la consola oculta la barra.
- Se envía al conectar (después de `profiles`), al pedir y tras cada cambio.

```json
{"type":"models.check","results":[{"slot":"llm","status":"ok","name":"hints","detail":"http://127.0.0.1:8080 (gemma…) answered 'ready' in 0.19 s"}]}
```
- `status` ∈ `ok|warn|fail` (en minúsculas en el cable; `check.py` usa `FAIL` en el informe de consola).
- `{"type":"preamble","chars":3120,"text":"## BACKGROUND\n…"}` — `text` = `Profile.preamble()` del `context` pedido.
- `profiles`: cada entrada gana `"chars": <int>` (longitud de `preamble()`); `p.profiles()` solo exige
  `id,label,language,mode`, así que es compatible. El evento puede llevar `"budget_chars"` opcional.
- `{"type":"notes","notes":[{"note_id":"n-1","text":"…","t":30.2}]}` — **nuevo**: lista completa de notas
  retenidas. Se envía a una consola que conecta con la sesión **no viva** si hay notas, y vacía tras
  `notes.clear`. En vivo siguen yendo los `note` individuales de siempre (sin cambios).

## Cambios de comportamiento en `core/server.py`

1. **Retención de notas (F2, R4):** quitar `self._user_notes.clear()` del manejo de `SessionStop`. Se limpian en
   `start_session` (ya ocurre, ~L1109) y con `notes.clear`. `finish_recording()` sigue guardándolas **antes**
   (si se graba, `user_notes` ya van al archivo). Documentar que, apagada la grabación, viven **solo en la
   memoria del core** hasta el próximo *Start*, `notes.clear` o reinicio.
2. **Saludo de conexión:** hoy el reenvío de notas está dentro de `if phase is LIVE` (`handle_console`, ~L810–842).
   Añadir el envío del evento `notes` cuando **no** es live y hay notas retenidas; y enviar `models`.
3. **Modelos (D8, D9):** el core debe poder **reconstruir** `recognizer`, `generator`, `assistant` con la
   nueva configuración sin reiniciar:
   - Mover `build_recognizer/build_generator/assistant_config/build_assistant` de `core/main.py` a un módulo
     importable por `server.py` (p. ej. `core/factory.py`; `main.py` los reexporta) para evitar el ciclo
     `main → server → main`.
   - `Core.reconfigure(settings)`: rechaza si la fase es `LIVE`; construye los nuevos objetos **antes** de
     sustituir los viejos (si la construcción falla, queda lo anterior y se informa `models_failed`); toma
     `_recognizer_lock`; cierra el reconocedor viejo si tiene recursos; pone el estado `llm` que informa `state` en `unknown`;
     difunde `models` y `state`. **El agente debe verificar** que ningún otro punto guarde referencias a los
     objetos viejos (p. ej. `Core.generator`/`assistant` y la propiedad de ~L397).
   - `core/models_config.py` (nuevo): cargar/guardar el overlay (atómico, `0600`), precedencia
     `CLI > overlay > toml > defaults`, validación por espacio, **redacción** de `api_key`, clasificación
     `local/remote` (06). Reutilizar el patrón de `ProfileStore.save` y de `default_remember_path`.
   - Arranque: `core/main.py` lee el overlay y lo fusiona sobre `config` antes de construir los backends.
4. **`models.check` es una tarea de fondo** (como las de pistas): `check_stt`/`check_llm` son síncronos y
   pueden tardar hasta `PROBE_TIMEOUT_S = 60 s`; `dispatch` se `await`ea secuencialmente por conexión y
   **bloquearía** el resto de comandos de esa consola. Ejecutar en `asyncio.to_thread` dentro de una `Task`
   propia, **una a la vez** (otra mientras corre ⇒ `bad_request` "a check is already running"), cancelada
   si la consola se desconecta. La sonda de un `draft` no envía texto de usuario (solo "Reply with the single
   word: ready" / 0.5 s de silencio), por eso no exige `confirm_remote`, pero el resultado incluye `locality`.
5. **Perfiles:** `ProfileStore.delete(profile_id)` (valida id; `FileNotFoundError` ⇒ `ProfileError`; `os.unlink`);
   el handler rechaza borrar el perfil de la sesión viva con el mismo estilo de mensaje que `save_profile`;
   `profiles_event` añade `chars` (calcular con `profile.preamble()`); handler de `profile.preview` que arma un
   `Profile` temporal y devuelve su `preamble()` (sin escribir nada).
6. **`notes.clear`:** vacía `_user_notes` si no es live (`bad_transition` si lo es) y difunde `notes` vacío.
7. **Estático (`serve_console`):** la salida de Vite añade `.png`, `.ico`, `.txt` y, según configuración,
   `.map`; completar `CONTENT_TYPES`. Mantener la protección `is_relative_to(root)` y `Cache-Control: no-store`.
   No hay rutas de cliente (la vista va en el hash), así que no hace falta *fallback* a `index.html`.
8. **Config (`core.toml.example` + doc):** `[llm] context_tokens = 16384`, `[server] models_editable = true`,
   `[server] models_overlay = ""` (vacío = ruta por defecto; `false` = no persistir).

## Grabación y revisión (R9–R11, ver 11)

### Comandos

| Comando | Campos | Fase | Respuesta |
|---|---|---|---|
| `session.config` | gana `record?` ∈ `off\|transcript\|audio` | como hoy (no live) | `state` |
| `recording.set` | `level` ∈ `off\|transcript\|audio` | **live** | `state` a todas. Bajar siempre; subir también (desde `off` con las líneas ya dichas); el audio solo una vez por sesión, si no ⇒ `bad_request` |
| `session.load` | `session_id` | cualquiera | evento `session` (al que pide) |
| `session.delete_audio` | `session_id` | cualquiera salvo la sesión que se está grabando | `sessions` a todas |
| `session.review` | `session_id` | **no live** | `review.start/delta/end` (tarea de fondo, una a la vez) |
| `review.cancel` | `review_id` | cualquiera | `review.end {reason: "cancelled"}` |
| `session.ask` (R11b) | `session_id`, `question` | **no live** | `ask.start/delta/end` con `session_id` |

`record` y `recording.set` ⇒ `bad_request` si `[session] record_from_console = false`. `session.review`,
`session.ask` ⇒ `bad_transition` con sesión viva. Ids por `_require_identifier` / `HistoryStore._check_id`.

### Eventos

- `state` gana `"recording": "off" | "transcript" | "audio"` (nivel **actual** de la sesión).
- `sessions` gana `"record": {"default": "off", "from_console": true}`, `"disk": {"used_bytes": …,
  "free_bytes": …}` y por entrada `duration_s`, `notes`, `audio_bytes` (0 sin audio). El `recording` booleano
  actual pasa a significar "la consola puede grabar" (D15) — o se elimina; decidirlo y actualizar los tests.
- `{"type":"session","recording":{…}}` — el `Recording.to_dict()` completo (schema 4).
- `{"type":"review.start","session_id":"…","review_id":"r-1","model":"…"}`, `review.delta {review_id,
  text}`, `review.end {review_id, reason}` con `reason` ∈ `done|cancelled|failed` (mismo patrón que `ask.*`).

### Audio por HTTP

`GET /sessions/<session_id>/audio.wav?token=<token>` en el mismo puerto (`process_request`, junto a
`serve_console`):

- Token comparado con `hmac.compare_digest` (como `Core.token_ok`); mal o ausente ⇒ `401`, sin cuerpo. **No**
  registrar la query en el log.
- WAV **estéreo compuesto al vuelo** (L = `mic.wav`, R = `far.wav`, 16 kHz s16le): cabecera de 44 bytes
  calculada; `data` = `4 × max(n_mic, n_far)` bytes; el byte `k` de `data` es la muestra `k // 4` del canal
  `(k % 4) // 2`; un carril más corto o ausente se rellena con ceros. Nada se escribe en disco.
- `Range: bytes=a-b` / `bytes=a-` ⇒ `206` con `Content-Range`, como máximo **1 MiB** por respuesta (los
  navegadores piden el resto); `Accept-Ranges: bytes`. **Verificado en la Fase 3** (websockets 17.4):
  `process_request` puede ser corrutina, el cuerpo se envía entero (sin streaming) y el parser HTTP solo acepta
  `GET` (no hay `HEAD`). Las lecturas van en `asyncio.to_thread`. Sin `Range` se responde como a `bytes=0-`
  (`206`).
- Seguridad: `session_id` validado (`_check_id`), sin salir de `sessions/` (`is_relative_to`). Solo esta ruta;
  ningún otro archivo de `sessions/` se sirve por HTTP.
- Safari exige respuestas `206` correctas para buscar en un `<audio>`: probarlo en iOS o declararlo no probado.

### Cambios en el core

1. `core/session/audio.py` (nuevo): `AudioRecorder(directory, t0)` con `write(lane, timestamp_us, pcm)`
   (encola), un hilo escritor, relleno con ceros de huecos, cabecera corregida en checkpoint y cierre,
   `close() → (t1, bytes)`. Enganche en `Core.admit` **antes** de `self.bleed.mic(pcm)`.
2. `history.py`: `SCHEMA_VERSION = 4`; `Recording.audio` y `Recording.reviews` opcionales; `from_dict` acepta 3
   y 4; `delete` borra también `<id>.audio/`; `delete_audio`; `list_sessions` con duración, notas y bytes.
3. `Core`: nivel de grabación por sesión en lugar de solo `history.enabled`; `recording.set` cierra el
   `AudioRecorder` (bajar) o lo crea con `t0 = ahora en el reloj de sesión` (subir); comprobación de espacio
   libre al empezar y cada minuto (`audio_min_free_mb`), con `error history_failed` y bajada a `transcript`.
4. Repaso (`session.review`): tarea de fondo (patrón de 08.4); prompt con resúmenes + líneas + notas, secciones
   fijas; guarda en `Recording.reviews` al terminar (`done`). El texto del prompt va en un archivo versionado
   (`core/prompts/…`), no inline.
5. `bench/merge_notes.py`: `_STAMP` acepta también `- [m:ss] texto` y `- [h:mm:ss] texto` (F13); si la sesión
   tiene `audio.t0`, usarlo como desfase y **no** estimarlo (F14). Test con ambos formatos.
6. Config (`core.toml.example` + doc en/es): `[session] record_audio = false`, `record_from_console = true`,
   `audio_min_free_mb = 1024` (valor elegido, no medido).

### Pruebas

- Parser: `record`, `recording.set`, `session.load`, `session.delete_audio`, `session.review`, `review.cancel`,
  `session.ask` (campos desconocidos, valores fuera de la lista, ids con `..`).
- `AudioRecorder`: una trama en `timestamp_us = X` cae en la muestra `X × 16000 / 10⁶`; huecos rellenos con
  ceros; cabecera válida tras cierre y tras "caída" (archivo sin cerrar); escritura fuera del bucle de eventos.
- Alineación de extremo a extremo con el reconocedor falso: una línea con `t = 3.0` ⇒ su audio empieza en la
  muestra 48 000 del WAV del carril.
- `recording.set`: bajar en vivo; subir una vez (`t0 > 0`); segunda subida ⇒ `bad_request`;
  `record_from_console = false` ⇒ `bad_request`; espacio insuficiente ⇒ baja a `transcript` con error.
- HTTP: token malo ⇒ 401; `Range` dentro, al final y fuera (`416`); WAV compuesto con un carril ausente;
  `session_id` con `..` ⇒ 404; `HEAD`.
- Historial: schema 3 se lee; `delete` borra la carpeta; `delete_audio` conserva el JSON.
- Repaso: no live ⇒ arranca; live ⇒ `bad_transition`; una a la vez; cancelable; se guarda en `reviews`
  (generador falso).

## Códigos de error

Añadir **uno**: `models_failed` — "No se pudo escribir el overlay de modelos o construir el nuevo backend; se
conserva la configuración anterior." Declararlo como `code = "models_failed"` en una excepción (`ModelsError`)
y documentarlo en la tabla de `protocol.md`/`protocol.es.md`: `tests/test_docs_match_code.py` exige que cada
código emitido esté documentado **y** viceversa. El resto usa `bad_request`, `bad_transition`, `device_error`
existentes.

Grabación y revisión (11) **no** añaden códigos: el audio que no se puede escribir o el disco lleno usan
`history_failed`; un repaso o una pregunta sobre una sesión pasada que falla usan `ask_failed` /
`ask_unavailable` (el mismo modelo de preguntas), más `review.end {reason: "failed"}`. Si al implementar resulta
que hace falta distinguirlos, añadir `review_failed` y documentarlo (el test de docs lo exige).

## Documentación que cambia (en inglés **y** español)

Además de lo de abajo: `docs/guides/` necesita una página de **grabación y revisión** (qué se graba, dónde,
cuánto ocupa, cómo borrarlo, consentimiento) y `protocol(.es).md` la sección de grabación y la ruta HTTP de audio.

`docs/architecture/protocol(.es).md` (comandos, eventos, ejemplos `{"type":…}` en una línea, tabla de errores,
sección *Models* y *Profiles*: `profile.delete`, `profile.preview`, `chars`; sección *Notes*: retención tras
*Stop*, `notes`, `notes.clear`) · `docs/guides/models(.es).md` (pantalla Models, overlay, precedencia, `--check`
sigue valiendo, seguridad del endpoint remoto) · `docs/guides/getting-started(.es).md` (flujo con consola nueva)
· `docs/architecture/overview(.es).md` (quitar "No framework"; mencionar Svelte) · `docs/development/setup(.es).md`
(layout `web/` + `console/` compilado; cómo construir) · `CONTRIBUTING.md` (Node, `npm ci`, tests de la consola)
· `docs/roadmap(.es).md` (M5/M6: lo construido) · el comentario de `CONSOLE_ROOT`. **El test de layout**
(`TestRepositoryLayout`) comprueba el listado de directorios: léelo antes de añadir `web/`.

## Pruebas nuevas (pytest, sin modelos reales, como el resto)

- Parser: cada comando nuevo (campos desconocidos, tipos, rangos, `confirm_remote`, ids).
- `models_config`: precedencia, overlay atómico `0600`, redacción de `api_key`, `api_key` omitida/vacía/nueva,
  clasificación local/remoto (IPv4/IPv6, CGNAT, nombres, fallo de resolución ⇒ remote).
- `Core.reconfigure`: rechazo en vivo; éxito en idle; fallo de construcción conserva lo anterior (`models_failed`);
  `llm` vuelve a `unknown`.
- `models.check`: no bloquea otros comandos; uno a la vez; se cancela al desconectar (servidor falso con
  `httpx.MockTransport`, patrón de `tests/test_check.py`).
- Perfiles: `delete` (feliz, inexistente, id con `..`, perfil en uso), `chars` = `len(preamble())`, `preview`
  idéntico a `preamble()`.
- Notas: sobreviven a `session.stop` sin grabación; se reenvían a una consola que conecta no-live; se limpian en
  `start_session` y con `notes.clear`; con grabación siguen yendo a `user_notes`.
- Estático: tipos de contenido nuevos; sin salida del directorio raíz (`..`).
