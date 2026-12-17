# 11 · Grabación desde la consola y revisión posterior a la reunión

Requisitos R9, R10 y R11 (01). Añadidos el 2026-12-13, después de escribir el resto del paquete; donde este
documento y uno anterior choquen, **manda este** (y el anterior ya está corregido para decir lo mismo).

## Por qué (lo que pasó en la reunión real del 2026-11-30)

La sesión `papa-lamula-20261130` se revisó después con herramientas de `bench/`, fuera de la consola:

1. El audio se grabó **aparte**, con `parec` (`recordings/papa-lamula-20261130/{mic,far}.wav`, ~70 MB cada uno),
   porque el core **no graba audio**: `[session] record` solo guarda transcripción, pistas, preguntas y notas
   (`core/session/history.py`, `Recording`).
2. El reloj del audio y el de la sesión no coincidían: `bench/merge_notes.py` tuvo que **estimar el desfase**
   comparando líneas (`review.md`: "Audio time = session time +171.2 s").
3. La revisión (`bench/offline_transcribe.py` → `bench/merge_notes.py` → `review.md`) es la "etapa final" de
   R4: existe, pero solo desde la terminal.

Lo que se pide: **grabar el audio desde la interfaz**, una **vista para ver las sesiones pasadas** con
transcripción, notas y audio **sobre la misma línea de tiempo**, y **hacer el análisis posterior desde la
consola**.

## Hecho clave del código (leído, no ejecutado)

El core ya tiene el audio y el reloj que hacen falta:

- `Core._ingest` → `Core.admit(lane, pcm, timestamp_us)` recibe **PCM de 16 kHz mono s16 ya decodificado**, por
  carril, tanto del cliente de captura (Opus decodificado en `handle_capture`) como de la captura local
  (`local_lane_frame`). Un solo punto de enganche cubre los dos caminos.
- `timestamp_us` sale de `Core.stamp(lane)`: microsegundos **desde el inicio de la sesión**, monótono por carril
  y que **sigue contando** a través de huecos (`max(previous + FRAME_US, arrived_us)`).
- `Line.t` es `started_at_s` del búfer del carril (`core/stt/whisper.py: _close_at`), en ese **mismo** reloj; las
  notas (`UserNote.t`), pistas (`Hint.at`) y preguntas (`Question.at`) también.

Consecuencia: si el core escribe cada trama en la posición `timestamp_us` del archivo (rellenando con silencio
los huecos), **la posición en el audio es igual a `t`** y no hay desfase que estimar. El agente debe **verificar**
esto con una prueba (una sesión falsa con un hueco conocido) antes de construir la vista encima.

## R9 · Grabar desde la consola

### Qué se graba

Tres niveles, elegidos **por sesión** en Inicio antes de *Start*:

| Nivel | Qué escribe | Por defecto |
|---|---|---|
| `off` | Nada | si `[session] record = false` (el default del proyecto) |
| `transcript` | Lo de hoy: `sessions/<id>.json` | si `[session] record = true` y `record_audio = false` |
| `audio` | Lo anterior **más** el audio de los dos carriles | si `[session] record = true` y `record_audio = true` |

- `audio` implica `transcript`: sin la transcripción no hay línea de tiempo que revisar.
- El default sigue siendo **apagado** (principio de privacidad del proyecto, `core.toml.example`). La consola
  solo cambia la sesión actual; **no reescribe `core.toml`**.
- `[session] record_from_console = true` (nuevo). Con `false`, el selector se muestra bloqueado con el valor
  del toml y el core rechaza `record` en `session.config` (`bad_request`). Para quien quiera que la política de
  grabación no dependa de quien tenga el token.

### Durante la llamada

- Se puede **bajar** el nivel en vivo (`audio → transcript → off`) con `recording.set` (08). Razón: si la otra
  parte pide no ser grabada, tiene que poder cumplirse **sin parar la sesión** (parar invalida la caché del
  prompt y corta las pistas).
- Se puede **subir**. Desde `off`, la grabación nueva arranca con las líneas ya dichas (el core las tiene);
  el audio empieza en ese momento (`audio.t0 > 0`). El audio corre **una sola vez** por sesión: no se puede
  volver a encender una vez apagado, así un solo tramo contiguo mantiene simple el mapeo `t ↔ posición`.
  (Implementado así en la Fase 3; la primera versión solo permitía `transcript → audio`.)
- Bajar el nivel **conserva** lo ya escrito; borrarlo es una acción aparte en la revisión (dos pasos, como
  borrar sesión). "Apagar y borrar lo grabado hasta ahora" queda **fuera de alcance** de esta entrega (se anota).
- El indicador global distingue: `● rec` (transcripción) y `● rec audio` (tono `danger`, siempre visible, phone
  y desktop). Es el comportamiento 9 de 00, ampliado.

### Consentimiento

Grabar la voz de otra persona puede requerir su consentimiento según la jurisdicción. Esta especificación no
resuelve eso; la UI lo **recuerda** la primera vez que se elige `audio` en un navegador ("Recording the other
person's voice may need their consent.") y no vuelve a molestar (`localStorage`, con `try/catch`).

### Formato en disco (D16)

```
sessions/
  2026-12-13T14-02-11+00-00.json        # como hoy, SCHEMA_VERSION = 4
  2026-12-13T14-02-11+00-00.audio/
    mic.wav                             # 16 kHz, mono, s16le
    far.wav
```

- **Dos WAV mono** con los mismos nombres que `recordings/<call>/` usa hoy: `bench/offline_transcribe.py`,
  `bench/replay_call.py` y `bench/merge_notes.py` los leen **sin cambios de formato**.
- Se graba el PCM **antes** del filtro de bleed (`self.bleed.mic(pcm)` lo modifica): se oye lo que entró, no lo
  que el filtro dejó.
- Tamaño (aritmética, no medición): 16 000 muestras/s × 2 bytes = 32 kB/s por carril ≈ **115 MB/h por carril,
  ~230 MB/h la sesión**. Comprimir (Opus/Ogg) queda para después: la reproducción en Safari de Ogg Opus no está
  verificada y WAV se sirve con `Range` sin transcodificar.
- Escritura: un `AudioRecorder` por sesión (`core/session/audio.py`, nuevo) con una cola y **un hilo** que
  escribe (nunca en el bucle de eventos). Posición de cada trama = `timestamp_us − t0`; si la trama llega más
  allá del final del archivo, rellena con ceros; si llega antes (no debería: `stamp` es monótono), se descarta y
  se cuenta en el log. Cabecera WAV con tamaño provisional, corregida en cada checkpoint y al cerrar; el
  servidor calcula el tamaño real del archivo al servirlo, así que una caída a mitad deja un archivo
  reproducible.
- Espacio: el core comprueba el espacio libre al empezar y cada minuto. Por debajo de
  `[session] audio_min_free_mb = 1024` (valor **elegido, no medido**) deja de grabar audio, conserva lo escrito,
  baja el nivel a `transcript` y emite `error {code: "history_failed", detail: "…disk…"}` (código existente).
- El JSON (schema 4) añade, opcional:
  `"audio": {"lanes": ["mic","far"], "rate": 16000, "t0": 0.0, "t1": 2731.4, "bytes": 174923776}`.
  Los archivos schema 3 se siguen leyendo (`audio` ausente = sin audio).
- `HistoryStore.delete` borra el JSON **y** la carpeta `.audio/`. Borrar solo el audio
  (`session.delete_audio`) deja la transcripción.

## R10 · Revisión de una sesión pasada (`#/history/<id>`)

Sustituye al visor de Markdown actual (07). Es la pantalla para **después** de la reunión: se usa sobre todo en
**desktop**; en phone funciona en una columna.

### Datos

`session.load {session_id}` → evento `session` con el `Recording` completo (líneas, pistas, preguntas,
resúmenes, notas, `audio`). Hoy solo existe `session.export` (Markdown). Tamaño esperado: una hora ≈ 1000
líneas (estimación), un mensaje JSON de unos cientos de kB; no hace falta paginar en esta entrega.

### Disposición

```
Desktop ≥ 1024
┌──────────────────────────────────────────────────────────────────────────────┐
│ ← Sessions   es-lamula-process · 2026-11-30 13:10 · 45:31 · ● audio           │
├──────────────────────────────────────────────────────────────────────────────┤
│ ▶  12:04 / 45:31   1× ▾   [mic ◉] [far ◉]                                      │  Player
│ ├──▮▮─▮▮▮──▮──────▮▮▮▮──▮──────────────────────────────────────────────────┤ │  Timeline
│ │   ▲N      ▲N  ◆        ◆   ▲N                                              │ │  marcas
├────────────────────────────────────────────────┬─────────────────────────────┤
│ [Search…]  ☑ them ☑ you ☑ notes ☐ hints ☐ Q&A  │  Notes ③ │ Hints │ Q&A │ Analysis│
│                                                │ ┌─────────────────────────┐ │
│ 11:58 THEM  …                                  │ │ 0:30 Two failed…  ▶ jump │ │
│ 12:04 YOU   … ◀ línea actual (sigue al audio)  │ │ 6:12 MQTT bridge…        │ │
│ 12:09 NOTE  …                                  │ └─────────────────────────┘ │
│ 12:15 HINT  … (solo si el filtro lo pide)      │  [Export notes] [Export .md] │
└────────────────────────────────────────────────┴─────────────────────────────┘
```

Phone: cabecera + `Player` compacto fijo arriba, `Timeline` debajo, pestañas **Transcript · Notes · Analysis**
(Hints y Q&A como filtros dentro de Transcript).

### Una línea de tiempo, todo sobre ella

- **Timeline** (`ReviewTimeline`, nuevo componente): barra de toda la sesión con
  - actividad por carril dibujada desde `lines[].t` y `dur` (dos franjas, colores `them`/`you`): **no** hace
    falta forma de onda ni decodificar el audio en el cliente;
  - marcas de notas (`note`), pistas (`hint`, opcional por filtro) y preguntas (`ask`);
  - el tramo con audio (`audio.t0…t1`); fuera de él, rayado: "no audio here";
  - cabezal de reproducción; clic/arrastre = buscar. Accesible: `role="slider"`, flechas ±5 s, `PageUp/Down`
    ±60 s, `aria-valuetext` "12:04 of 45:31".
- **Transcripción**: misma `TranscriptView` de 04 en modo "revisión" (sin partials). Cada línea muestra su `m:ss`.
  - Clic en una línea ⇒ el audio salta a `line.t − 1 s` (un segundo antes: el inicio del enunciado es
    aproximado) y reproduce si ya reproducía.
  - Con el audio sonando, la **línea actual** (la última con `t ≤ currentTime`) se resalta y la lista la sigue,
    salvo que el lector haya hecho scroll (misma regla "pegado" que el comportamiento 11; botón
    **↓ Follow audio**).
  - Notas, y opcionalmente pistas y preguntas, intercaladas por `t`/`at`.
- **Notas**: el mismo `NotesPanel` de 04 (clic = salta transcripción **y** audio a ese momento).
- **Búsqueda** en el cliente (texto de líneas y notas; sin acentos ni mayúsculas): resultados como marcas en el
  Timeline y `Enter` / `Shift+Enter` para siguiente/anterior.

### Reproductor (`Player`)

- **Un solo `<audio>`** contra `/sessions/<id>/audio.wav?token=…`: el core **compone al vuelo** un WAV
  **estéreo** (izquierda = mic, derecha = far) intercalando los dos archivos mono, con soporte de `Range` (08).
  Razón: dos `<audio>` sincronizados derivan; decodificar una hora en Web Audio (`decodeAudioData`) son cientos de
  MB en memoria (en un celular, no).
- **Solo/mute por carril** con Web Audio sobre el mismo elemento: `MediaElementSourceNode` →
  `ChannelSplitter` → una ganancia por carril → `ChannelMerger` (mono a ambos oídos). Sin decodificar el archivo
  entero. Si `AudioContext` no está disponible, el reproductor funciona igual sin solo/mute.
- Velocidad 1× / 1.25× / 1.5× / 2× (`playbackRate`, con `preservesPitch`). Atajos (solo con el foco fuera de
  inputs, como el comportamiento 14): `Space` play/pausa, `←/→` ±5 s, `J/L` ±15 s.
- Sin audio en la sesión: el `Player` no aparece y el Timeline sigue funcionando para navegar.
- La URL lleva el token en la query, como la consola. **No** se pone el token en el `download` de un enlace
  visible; la descarga del audio se hace con `fetch` + Blob solo si el usuario lo pide (y avisa del tamaño).

### Lista de sesiones (`#/history`)

Cada fila: fecha (`started_at`), perfil, **duración**, `N lines · M notes`, badge **audio** con tamaño (`230 MB`),
**Open**, **Delete** (dos pasos; con audio, el texto dice cuánto se libera). Pie: espacio total usado por
`sessions/` y libre en disco (del evento `sessions`, 08).

## R11 · Análisis posterior desde la consola

"Análisis" aquí es la **etapa final** de R4 (A1, ya resuelto en 01): convertir la llamada en una lista de cosas
que hacer, mezclando las notas manuales con lo dicho. Se construye en dos pasos y el segundo es opcional.

### R11a · Repaso automático (`Analysis` → **Review the call**) — en alcance

- `session.review {session_id}` arranca una tarea de fondo (como `models.check`: una a la vez, cancelable,
  sin bloquear otros comandos) que usa el **modelo de preguntas** (`[assistant]`, o el de pistas si no hay).
- Entrada: las líneas, los **resúmenes** guardados (`Recording.notes`, para no exceder el contexto: una hora de
  transcripción puede pasar de 16k tokens — estimación) y las **notas manuales**. Salida en Markdown con
  secciones fijas: **Decisions**, **To do** (cada punto con su `[m:ss]` y origen: `note` / `transcript` /
  `both`, el pedido de 2026-11-30), **Open questions**.
- Se guarda en el JSON de la sesión (`"reviews": [{"at": "<iso>", "model": "<nombre>", "text": "…"}]`, la
  última se muestra; regenerar añade otra). Se muestra en streaming (`review.start/delta/end`, mismo patrón que
  `ask.*`).
- Cada `[m:ss]` del texto es un enlace que salta transcripción y audio.
- **Solo con la sesión no viva**: comparte el servidor de modelos con las pistas.
- Las notas **sí** llegan al modelo aquí, y solo aquí, y solo cuando el usuario pulsa el botón: R4 dice "no van
  al LLM **por ahora**, pero sí a la etapa final". El texto del botón lo dice: "Sends the transcript and your
  notes to the questions model."

### R11b · Preguntas sobre una sesión pasada — en alcance si R11a funciona

El mismo `AskPanel` de 04 dentro de la revisión, con `session.ask {session_id, question}`: contexto =
resúmenes + líneas recientes alrededor del cabezal (o las que quepan). Mismo modelo y mismas reglas que R11a.

### R11c · Retranscripción con un modelo mejor — fuera de esta entrega

`bench/offline_transcribe.py` sobre el audio grabado da mejor texto que el vivo (memoria del proyecto
`turbo-eval`). Llevarlo a la consola implica una cola de trabajos largos y elegir modelo; se anota como
siguiente paso. Mientras tanto, con R9 el comando de terminal funciona sin estimar desfases: el audio ya está en
el reloj de la sesión (`audio.t0`), y `merge_notes.py` debe usar `audio.t0` cuando exista en vez de buscar el
desfase por coincidencia de líneas.

## Criterios de aceptación

- [ ] En Inicio se elige `off / transcript / audio` antes de *Start*; el valor por defecto sale del toml.
- [ ] Con `audio`, tras *Stop* existen `sessions/<id>.audio/{mic,far}.wav` y una línea dicha en el segundo `t`
      se oye en el segundo `t` del WAV (prueba con el reconocedor falso y un hueco conocido en la captura).
- [ ] En vivo, bajar a `off` detiene la escritura en ≤ 1 s, el indicador cambia en todas las consolas y lo
      escrito se conserva.
- [ ] `record_from_console = false` bloquea el selector y el core rechaza el cambio.
- [ ] Con menos espacio que `audio_min_free_mb`, el audio se detiene con aviso y la sesión sigue.
- [ ] En la revisión: clic en línea o en nota ⇒ el audio suena desde ese momento; reproduciendo, la línea actual
      se resalta y la lista la sigue; solo/mute por carril funciona en Chrome y Firefox de escritorio
      (Safari iOS: declarar probado o no probado).
- [ ] `Range` en el audio: buscar al minuto 40 de una sesión de 45 min empieza a sonar sin descargar el archivo
      entero (comprobar en la pestaña de red).
- [ ] Un archivo schema 3 (sin audio) se abre en la revisión sin `Player` y sin errores.
- [ ] Borrar una sesión con audio borra también la carpeta `.audio/`; borrar solo el audio conserva el JSON.
- [ ] *Review the call* produce **Decisions / To do / Open questions**, cada punto con `[m:ss]` enlazado; no
      se puede lanzar con una sesión viva.
