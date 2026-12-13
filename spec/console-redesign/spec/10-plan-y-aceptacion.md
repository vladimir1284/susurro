# 10 · Plan por fases, aceptación, riesgos y matriz de pruebas

## Regla de oro del trabajo

Cada fase es **un PR revisable** y deja el repo **verde**: `ruff check .`, `pytest -q`, `npm run check`,
`npm test`, `npm run build` con `console/` sin diferencias pendientes, y los tests de documentación
(`tests/test_docs_match_code.py`, `tests/test_repo_docs.py`). Lo que no se ejecuta no se afirma: si algo no
se pudo probar (p. ej. un dispositivo físico), **se rotula como no ejecutado** en el PR y en el código
(convención de `CONTRIBUTING.md`).

## Fases

### Fase 0 · Andamio y sistema de diseño
- Crear `web/` (Vite + Svelte 5 + TS + Tailwind v4), con la versión de Node fijada (09), copiar `tokens/theme.css` como `app.css` y
  `tokens/theme-vars.css`; script de tema inline; `tools/check_contrast.py` en CI (debe salir 0).
- Componentes base de `components/ui/` con una página interna de **catálogo** (`#/_catalog`, solo en dev) que
  los muestra **todos** en ambos temas y en 360 px y 1280 px.
- `lib/i18n`, `lib/theme.ts`, `lib/view.ts`, `lib/socket.ts`, `lib/protocol.ts`.
- **Aceptación**: el catálogo se ve correcto en claro/oscuro; `check_contrast.py` = 0 fallos; build commiteado;
  la consola vieja **sigue** sirviéndose (aún no se sustituye).

### Fase 1 · Reducer y paridad
- Portar `state.js` → `state.ts` con **todas** sus funciones y portar las clases de "view model" de
  `tests/test_console.py` a Vitest (09). Añadir los tests nuevos: dedupe de líneas (F12), notas persisten a
  `idle/configured` y se vacían al entrar en `live` (D7).
- **Aceptación**: Vitest cubre cada prueba de reducer existente (mapa vieja→nueva en el PR).

### Fase 2a · Core: notas retenidas (R4) — PR pequeño
- Retención de notas tras *Stop*, saludo con `notes` no-live, `notes.clear` (08.1, 08.2, 08.6) + tests +
  docs en/es. `bench/merge_notes.py` acepta `- [m:ss] texto` (F13) + test.
- No toca la UI: se puede mergear con la consola vieja.

### Fase 2b · Consola en vivo + notas (R2, R3, R4)
- UI: StatusBar, HintCard + chips (F9), TranscriptView, NotesPanel con salto y exportación, Composer, AskPanel,
  Stop con confirmación, wake lock, Banner de enlace, "Última sesión" en Inicio.
- Corregir F1 (modo) y F8 (aria-live).
- **Aceptación**: los criterios de 04 (todos), en phone (360×740) y desktop (1280×800), claro y oscuro.
- Conmutar el core a servir la consola nueva **en esta fase** (la vieja se elimina aquí), con las pruebas
  Playwright portadas para lo ya cubierto. La fuente y `console/` van en commits separados (R-5).

### Fase 3 · Core: grabación de audio (R9)
- `AudioRecorder`, nivel por sesión (`session.config.record`, `recording.set`), schema 4, borrar audio,
  espacio en disco, ruta HTTP con `Range`, `merge_notes` usa `audio.t0` (08, "Grabación y revisión") + tests +
  docs en/es.
- **No depende de la consola nueva**: se puede adelantar y hasta poner un selector mínimo en la consola vieja
  para empezar a grabar reuniones reales ya. Si se adelanta, la prueba de alineación (`t = 3.0` ⇒ muestra 48 000)
  es la primera que se escribe.
- **Aceptación**: criterios de 11 que no son de UI.

### Fase 4 · Revisión de sesiones (R10)
- Selector Record en Inicio, `● rec audio`, bajar en vivo; lista de Sesiones; pantalla de revisión con `Player`,
  `ReviewTimeline`, transcripción que sigue al audio, notas con salto, búsqueda, export.
- **Aceptación**: criterios de UI de 11; probar con una grabación real de ≥ 45 min (p. ej. una de `recordings/`
  convertida, o la primera reunión grabada con la Fase 3).

### Fase 5 · Perfiles (R5)
- Core: `profile.delete`, `chars` en el listado, `profile.preview`, presupuesto (08.5) + tests + docs.
- UI: lista, editor, duplicar, borrar con dos pasos, SizeMeter, PromptPreview, selector de Inicio, plantillas,
  guarda de cambios sin guardar, solo lectura para el perfil en uso.
- **Aceptación**: criterios de 05.

### Fase 6 · Modelos (R6)
- Core: `core/factory.py`, `core/models_config.py`, `Core.reconfigure`, comandos/eventos de 08, `models.check`
  como tarea de fondo, clasificación local/remoto, `models_failed` + tests + docs.
- UI: pantalla Models, asistente "Connect", Test, `ReadinessList` de Inicio, pill "remote model",
  bloque TOML equivalente, Reset.
- **Aceptación**: criterios de 06. Probar con una persona que no conozca el toml (≤ 4 pasos).

### Fase 7 · Análisis posterior (R11)
- `session.review` (repaso: Decisions / To do / Open questions con `[m:ss]` y origen), `review.*`, pestaña
  Analysis en la revisión; luego `session.ask` (R11b). Después de Modelos porque usa el modelo de preguntas
  configurado allí.
- **Aceptación**: criterios de análisis de 11; comparar a mano un repaso contra el `review.md` de la reunión
  del 2026-11-30 (cualitativo; no hay métrica).

### Fase 8 · Audio, pulido y a11y
- Audio (conservar la lógica), estados vacíos, primera ejecución, `ErrorStack`.
- Pasada de a11y (teclado, 200 % de zoom, 320 px), pasada visual en ambos temas, rendimiento en el
  dispositivo más modesto disponible.
- **Aceptación**: criterios de 07 y la matriz de abajo.

### Fase 9 · Documentación y limpieza
- Docs en/es (lista en 08), `CONTRIBUTING.md`, `core.toml.example`, roadmap. Quitar restos de la consola vieja.
- **Aceptación**: `docs.yml` construye; los tests de documentación pasan; un lector nuevo puede seguir
  `getting-started` con la consola nueva.

## Matriz de verificación manual (por fase que toque UI)

| Eje | Valores |
|---|---|
| Tema | claro · oscuro · System (cambiar el del SO con la página abierta) |
| Pantalla | 360×740 · 390×844 · 768×1024 · 1280×800 · 1920×1080 |
| Navegador | Safari iOS · Chrome Android · Chrome/Firefox/Safari de escritorio |
| Red | LAN `http://IP:8723` (sin contexto seguro: **sin** `wakeLock` ni `clipboard`) · localhost |
| Estados | sin perfiles · sin modelos · modelo caído · socket caído · token rechazado · grabando · carril con problema |
| Flujos | primera ejecución → crear perfil → conectar modelos → Record: audio → Start → pista → nota → clic en nota → bajar a transcript → Stop → Review → clic en nota (suena) → repaso → exportar notas |
| Teclado | Tab/Shift-Tab, `Space` pista, `Escape`, foco visible, hojas y diálogos |
| Reconexión | cortar el Wi-Fi del celular 10 s a media sesión (sin recargar): sin líneas duplicadas |

Las capturas de claro/oscuro de cada pantalla van en el PR. Lo que no se pueda probar en un dispositivo real
(p. ej. Safari iOS) se declara **no probado**.

## Riesgos

| # | Riesgo | Mitigación |
|---|---|---|
| R-1 | `wakeLock` y `clipboard` **no existen por HTTP en LAN** (contexto no seguro): el celular puede bloquearse a media llamada | Detectar y degradar (04); el core ya reenvía la sesión al reconectar; documentar HTTPS opcional (no probado) |
| R-2 | Un `base_url` editable permite desviar audio/transcripciones con solo el token | D9: `confirm_remote` exigido en el **core**, pill permanente, `models_editable`, `api_key` nunca expuesta |
| R-3 | Reconstruir backends en caliente puede dejar referencias viejas | Construir antes de sustituir; verificar todos los usos de `generator/assistant/recognizer`; tests de `reconfigure` |
| R-4 | `models.check` de 60 s bloquea los demás comandos de la consola | Tarea de fondo, una a la vez, cancelable (08.4) |
| R-5 | Commitear el build ensucia los diffs | Verificación en CI de que coincide; el PR de UI separa fuente y `console/` en commits distintos |
| R-6 | Portar 92 pruebas puede perder cobertura silenciosamente | Mapa vieja→nueva obligatorio; no borrar sin sustituir (09) |
| R-7 | Los umbrales del medidor de perfiles y `CHARS_PER_TOKEN` son **estimaciones** | Rotuladas como tales en UI, código y docs; constantes únicas; calibrables con `bench/ask_eval.py` |
| R-8 | La doc y el código se desincronizan | `test_docs_match_code.py` + `test_console_protocol_sync.py` (09) |
| R-9 | Svelte/Tailwind añaden Node a quien solo quiere usar el producto | D2: el build commiteado mantiene el camino sin Node |
| R-10 | Grabar audio de terceros sin su consentimiento | Apagado por defecto, aviso la primera vez, `● rec audio` siempre visible, bajar en vivo sin parar (11) |
| R-11 | Disco: ~230 MB/h (aritmética) llena un disco pequeño en semanas | Tamaños en la lista, espacio libre en Inicio, corte automático con `audio_min_free_mb`, borrar solo audio |
| R-12 | `process_request` de `websockets` puede no permitir streaming ni ser asíncrono: servir audio podría frenar el bucle | Respuestas `206` de ≤ 1 MiB; verificar la API antes de construir; `to_thread` si hace falta (08) |
| R-13 | Safari iOS y la búsqueda en `<audio>` con `Range` | Probar en dispositivo o declarar no probado; el Timeline funciona sin audio |
| R-14 | El repaso puede no caber en el contexto (una hora > 16k tokens, estimación) | Usa los resúmenes guardados; avisar si se omitieron líneas (como `context.omitted` hoy) |

## Fuera de alcance de esta entrega

Editar/borrar notas (A2) · enviar notas al LLM durante la llamada (R4; en el repaso sí, D18) · retranscripción offline desde la consola (R11c) · "apagar y borrar lo grabado hasta ahora" en vivo · comprimir el audio (Opus) · forma de onda · PWA instalable
(A5) · traducción de la UI (A4/D13) · editar `[vad]`/`memory_*` (06, Fase 2) · arrancar/parar servidores de
modelos · escanear la red · cuentas/autenticación (el token sigue siendo el esquema) · soporte de macOS en
captura · cambios en el pipeline de audio o de inferencia.

## Definición de terminado

1. Todos los criterios de aceptación de 04, 05, 06, 07 y 11 cumplidos y verificados (marcados en el PR).
2. CI verde (pytest, ruff, svelte-check, vitest, build sin diff, contraste = 0 fallos, docs).
3. Matriz manual ejecutada o declarada no probada por celda.
4. Documentación en inglés y español actualizada.
5. Sin números inventados: lo no medido, rotulado como estimación; lo no ejecutado, rotulado como tal.
6. Ninguna regresión de los 18 comportamientos de `00-contexto.md` (cubiertos por pruebas).
