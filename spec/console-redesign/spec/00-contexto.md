# 00 · Contexto: qué es Susurro y cómo es la consola hoy

Línea base: repo `vladimir1284/susurro`, commit `a7ec7f80188cfc7c36bd49e5a1020c7a985b1ca2` (2026-12-10).
Todo lo de este documento se verificó leyendo ese código; lo que es inferencia lo dice.

## El producto

Copiloto local para reuniones y entrevistas. Tres procesos:

```
capture client ──Opus/WS──▶ core ──JSON/WS──▶ consola (navegador)
(mic + loopback, Linux)     (VAD, STT, LLM)    (celular / 2.ª pantalla)
```

- **Dos carriles de audio** (`mic` = tú, `far` = la otra parte) que nunca se mezclan.
- El core transcribe, y genera **pistas** (hints) con un LLM local; también responde **preguntas** escritas
  y resume llamadas largas (memoria del asistente).
- El prompt es *append-only* (caché de prefijo): el perfil se precarga al iniciar y **no puede cambiar
  en vivo**. Esto condiciona la UI de perfiles y de modelos (ver 05 y 06).
- Privacidad: grabar sesiones está **apagado por defecto** y la consola muestra un indicador siempre que
  esté activo. No se debe debilitar.
- El core sirve la consola como archivos estáticos en el mismo puerto que los WebSockets
  (`core/server.py: serve_console`, `CONSOLE_ROOT = <repo>/console`). El token va en `?token=` y es
  una **credencial de escritura** (puede escribir perfiles).

### Contexto de uso que define el diseño (aclarado por el dueño)

- La reunión ocurre en **otra PC**. El **celular es solo para Susurro**: es el dispositivo que se mira de
  reojo durante la llamada. No hay otra app que compartir pantalla en el celular.
- En escritorio se usa en una segunda pantalla o ventana.
- El dueño es desarrollador y quiere configurar casi todo desde la consola; otras personas deben poder
  usarlo diciendo "dónde están mis modelos" de forma simple.

## Inventario de la consola actual (`console/`)

| Archivo | Líneas | Qué es |
|---|---|---|
| `index.html` | 160 | Un `header` con ~15 controles, paneles `audio`, `history`, `editor` (hidden), `main#transcript`, form de nota, panel de preguntas, panel de pista |
| `app.js` | 832 | Cableado socket→DOM. Reconstruye listas completas en cada evento |
| `state.js` | 411 | **Modelo de vista puro**: `apply(state, event)`; sin DOM ni sockets. Es la parte mejor diseñada: conservarla |
| `console.css` | 417 | Tema oscuro único, variables en `:root`, un solo `@media (max-width: 480px)` |

### Eventos que la consola consume (reducer de `state.js`)
`connection` (local), `state`, `profiles`, `sessions`, `export`, `profile`, `transcript.partial`,
`transcript.final`, `hint.start/delta/end`, `ask.start/delta/end`, `note`, `devices`, `levels`,
`context`, `error`.

### Comandos que la consola envía (`app.js`)
`session.config`, `session.start`, `session.stop`, `hint.request {mode}`, `hints.auto`, `bleed.set`,
`devices.open/close/select/probe`, `sessions.request`, `session.export`, `session.delete`,
`profile.request`, `profile.save`, `note.add`, `ask.request`, `ask.cancel`.
Esquema completo y validación estricta: `core/protocol.py` y `docs/architecture/protocol.md`.

## Comportamientos que hay que conservar (cada uno está en un comentario del código porque costó un bug)

1. Un **partial** se *reemplaza* por carril; el `final` lo sustituye solo en su carril.
2. Una pista **cancelada** desaparece (no se atenúa). Una **respuesta** cancelada o fallida *se queda*.
3. Un `hint.delta` de una pista reemplazada se **descarta**.
4. Al reconectar, el core reenvía la sesión: `note` y `ask.start` ya conocidos se **reemplazan/deduplican**.
5. **Ningún perfil viene preseleccionado**: el perfil fija idioma y estilo; arrancar con el equivocado
   transcribe en el idioma equivocado. *Start* queda deshabilitado hasta elegir uno a propósito.
6. El selector de perfil se **bloquea en vivo** (cambiarlo invalida la caché del prompt) y el core también
   rechaza guardar el perfil en uso.
7. El editor lo abre **el usuario**, nunca la llegada de un evento (un `profile` también responde a un
   refresco; abrirlo solo a media llamada sería hostil). Los campos se rellenan **una vez por perfil
   cargado** (si no, el cursor salta mientras se escribe).
8. `levels` llega 10 veces por segundo: solo deben repintarse los medidores, nunca la transcripción, y
   reconstruir un `<select>` bajo un desplegable abierto lo cierra (en Svelte: listas con clave y
   `levels` en su propio store).
9. Indicador **● recording** visible siempre que el core grabe, con el panel abierto o no.
10. Borrar una sesión grabada es irreversible: **dos clics** (el primero arma, el segundo borra).
11. La barra de scroll de transcripción y de preguntas se queda **pegada abajo** salvo que el lector haya
    subido (moverla sería grosero).
12. Latencia: mediana de las últimas 9 mediciones de TTFT; ámbar si supera **1000 ms** (el presupuesto de
    diseño del proyecto). Una pista cancelada también cuenta su latencia.
13. Con el socket caído **nada se ofrece**: todo deshabilitado y un aviso (`linkText`) que distingue
    "reconectando" de "token rechazado" (cierre 1008; reintento lento, 5 s).
14. `Space` envía una pista **solo** cuando el foco está en `body`; `Escape` saca el foco de los inputs.
15. Inputs de **≥16 px** (iOS hace zoom si no), objetivos táctiles de **≥44 px**, `100dvh`.
16. `?profile=` preselecciona un perfil (marcador directo a una sesión); `?language=` y `?mode=` existen
    pero ver "Defectos" (mode).
17. Pasos de `bleed`: `[0, 1, 1.5, 2, 3, 4, 6, 8]` (máx. 8 = lo que acepta el core).
18. El pill de modelo: `stt === "loading"` ("loading speech model…") y `llm === "unavailable"`
    ("no model server"). Una pista que "completa" sin texto fue un bug real (108 pistas seguidas).

## Defectos y confusiones encontrados (la especificación los corrige)

| # | Hallazgo | Evidencia | Estado |
|---|---|---|---|
| F1 | El **modo** del perfil se ignora al arrancar: `const MODE = params.get("mode") ?? "conversational"` nunca queda vacío, y se envía `mode: MODE \|\| profile.mode`; `hintMode()` también prefiere `MODE`. El core solo valida el idioma (`server.py`, `SessionConfig`). Lo leí en el código; **no lo ejecuté**. | `app.js` L13, L682, L819 | Corregir (05) |
| F2 | Las notas manuales **se pierden al parar** la sesión si no se graba: `session.stop` llama `_user_notes.clear()` y el reducer las vacía en `idle/configured`. Con grabación activa quedan en `user_notes` del archivo. | `server.py` ~L909; `state.js` L112–120 | Corregir (04, 08) |
| F3 | "Notes" significa **tres cosas**: notas manuales, notas-resumen de memoria del asistente (pill `memory: N notes`), y la sección "Notes" del perfil. | `index.html`, `app.js`, `profiles.py` | Renombrar (03) |
| F4 | Las notas manuales **no llegan al LLM** (solo se guardan, difunden y exportan). Inferencia por `grep` de `UserNote` (solo `server.py`, `history.py`). Es lo que el dueño quiere por ahora. | — | Mantener |
| F5 | El header mezcla *preparar* (perfil, editar, nuevo, historial, audio) con *operar* (hint, stop, auto hints, bleed). ~15 controles que en un celular ocupan media pantalla. | `index.html` | Rediseñar (02) |
| F6 | Los paneles (audio, historial, editor) se insertan entre el header y la transcripción con `max-height` 60–70 dvh: **empujan** el contenido en vez de superponerse. | `console.css` | Rediseñar |
| F7 | `viewport-fit=cover` sin ningún `env(safe-area-inset-*)`. | `index.html`, `console.css` | Corregir |
| F8 | El panel de pista usa `aria-live="assertive"` mientras **se escribe token a token**: un lector de pantalla leería cada delta. | `index.html` L151 | Corregir (04) |
| F9 | No hay forma de elegir el **estilo** (modo) de una pista concreta, aunque `hint.request` lo admite. | `app.js` | Añadir (04) |
| F10 | El id de un perfil nuevo es una fecha (`profile-2026-12-13-11-53`); no se puede borrar ni duplicar; no hay medida del tamaño del contexto aunque el contexto del modelo es limitado (16k tokens). | `app.js blankProfile` | Corregir (05) |
| F11 | **No hay UI de modelos.** Todo está en `core.toml` + flags de `llama-server`/`whisper-server`; la consola solo muestra un pill de estado. El core construye reconocedor/generador una vez al arrancar (`core/main.py`), sin recarga. | `core/main.py`, `docs/guides/models.md` | Construir (06, 08) |
| F12 | Un `transcript.final` **no se deduplica**: el reducer lo añade siempre, y el core reenvía **todos** los finales a una consola que reconecta con vida (`server.py` ~L810). Notas y preguntas sí tienen test de "no se duplican" (`test_a_replayed_note_is_not_shown_twice`, `test_a_replayed_thread_is_not_doubled`); las líneas no. Si el socket se corta y se reabre sin recargar la página (un parpadeo de Wi-Fi del celular), las líneas se **duplicarían**. Inferencia por lectura, **no ejecutado**; `seq` es por carril en el reconocedor falso (`self._seq[lane]`) **y en `core/stt/whisper.py`** (`_LaneBuffer.seq`, un búfer por carril; comprobado por lectura el 2026-12-13), por lo que la clave es `lane + seq`. | `state.js` L145–155; `server.py` L810–816 | Corregir (04, 09) |
| F13 | El formato de exportación de notas propuesto (`- [m:ss] texto`) **no lo lee** la etapa posterior que ya existe: `bench/merge_notes.py --notes-file` espera `m:ss texto` (regex `_STAMP`), así que no encuentra la marca de tiempo en ninguna línea. | `bench/merge_notes.py` `_STAMP` | Corregir (04, 08: el regex acepta ambos) |
| F14 | El core **no graba audio**. En la reunión real del 2026-11-30 se grabó aparte con `parec` y `merge_notes.py` tuvo que estimar el desfase entre relojes (+171.2 s en `recordings/papa-lamula-20261130/review.md`). | `core/session/history.py` (`Recording` sin audio); `bench/record_call.py` | Construir (11) |
| F15 | Las sesiones grabadas solo se ven como Markdown (`session.export`); no hay forma de recorrer una llamada pasada con su audio, ni de hacer el repaso posterior desde la consola. | `app.js` (visor de historial) | Construir (11) |

## Lo que ya existe después de la llamada (no estaba en la primera versión de este paquete)

La primera versión decía que no había ninguna etapa posterior a la llamada. **Sí la hay**, en `bench/`, desde el
commit `24ff3b0` (2026-11-30), y se usó en una reunión real:

| Herramienta | Qué hace |
|---|---|
| `bench/record_call.py` | Graba `mic.wav` y `far.wav` (16 kHz mono) con `parec`/`ffmpeg`, fuera del core |
| `bench/offline_transcribe.py` | Retranscribe esos WAV por carril (VAD silero + whisper turbo) → `transcript_offline.jsonl` |
| `bench/merge_notes.py` | Une las `user_notes` de la sesión grabada con la transcripción offline (estima el desfase de relojes) → `review.md`, "la entrada al repaso que convierte una llamada en una lista de cosas que hacer" |

La nueva consola debe **alimentar** estas herramientas (mismos nombres de archivo, mismo reloj) y llevar a la UI
lo que se usa de ellas (11). No se borran.

## Tests y documentación que el cambio toca (el agente debe leerlos antes)

- `tests/test_console.py`: pruebas **Playwright en Python** contra `console/` con selectores por `id`
  (`#start`, `#profile`, `#note-input`…). Hay que **portarlas**, no borrarlas (ver 09: mapa de selectores).
- `tests/test_docs_match_code.py`: exige que **cada código de error emitido esté documentado y viceversa**,
  que los ejemplos JSON de `docs/architecture/protocol.md` parseen y sean tipos conocidos, y que el
  listado de layout del repo coincida. Todo cambio de protocolo implica actualizar la doc.
- Convenciones de `CONTRIBUTING.md` (obligatorias): **no inventar mediciones** (lo no medido se rotula como
  estimación), **etiquetar código no ejecutado**, documentación **en inglés y español o en ninguno**
  (`page.md` + `page.es.md`), el prompt es append-only.
- Docs que dicen "sin build step / sin framework" y habrá que corregir: `docs/architecture/overview.md`
  ("No framework"), `docs/development/setup.md` (layout: "static web UI, no build step"),
  comentario en `core/server.py` sobre `CONSOLE_ROOT`.
