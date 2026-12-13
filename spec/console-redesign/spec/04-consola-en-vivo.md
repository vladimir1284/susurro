# 04 · Consola en vivo (pista, transcripción, notas, preguntas)

Cubre R2, R3 y R4. Layouts y wireframes: 02. Componentes base: 03.

## Datos y reducer (cambios sobre `state.js`)

Se porta a `lib/state.ts` conservando la forma `apply(state, event)`. Cambios **obligatorios**:

1. **Notas persisten tras Stop (F2, R4).** El reducer ya no vacía `notes` en `idle/configured`. Las notas se
   vacían al **entrar** en `live` desde un estado no vivo (sesión nueva). Lo demás (`lines`, `partials`,
   `hint`, `asks`, `context`) sigue vaciándose en `idle/configured`, como hoy.
   El servidor debe conservarlas y reenviarlas (08).
2. **Deduplicar líneas (F12).** `transcript.final` ignora un final cuyo `lane+seq` ya esté. Test nuevo:
   "un final reenviado no se muestra dos veces", igual de explícito que el de notas.
3. **Nota con ancla.** Cada nota guarda `{id, text, t}` (igual que hoy). El ancla en la transcripción es
   **la fila de nota en línea** (id de DOM `note-<id>`), ya ubicada por la regla de `timeline()`:
   "después de la última línea con `line.t <= note.t`; si no hay, al principio". **No** se inventa otra regla.
4. `timeline()` se conserva (el orden de llegada de las líneas no se reordena por tiempo: los finales de
   los dos carriles no llegan en orden temporal, y reordenarlos bajo el lector sería peor).
5. Nuevo estado de UI (no del protocolo, vive en el store): `hintStyle` (estilo elegido para el botón Hint),
   `pinned` (transcripción pegada abajo), `highlightNoteId`, `view`, `sheet`.

## Barra de estado (`StatusBar`)

Una fila, **sin saltos de línea** en phone. Contenido por prioridad:

| Elemento | Phone | Desktop | Fuente |
|---|---|---|---|
| Pill de sesión (`live` + tiempo transcurrido, opcional) | ✔ | ✔ | `state.session` |
| `LaneIndicator` mic / far (● / ○, mini medidor, rojo si hay problema) | ✔ | ✔ | `state.lanes`, `laneHealth()` |
| `● rec` / `● rec audio` (11) | ✔ siempre | ✔ siempre | `state.recording` (`off`/`transcript`/`audio`) |
| Bajar la grabación (`audio → transcript → off`) | Menú ⋯ | ✔ junto al indicador | `recording.set` (11) |
| Latencia mediana (ámbar > 1000 ms) | Hoja *Status* | ✔ | `medianLatency()` |
| "remote model: host" | ✔ si aplica (danger) | ✔ | evento `models` (06) |
| `memory: N summaries` / "missing part" | Pestaña Ask | Pestaña Ask | `state.context` |
| Auto hints on/off | Menú ⋯ | ✔ | `state.hintsAuto` |
| Bleed (`speakers ×2 − +`) | Hoja *Audio & speakers* | ✔ compacto | `state.bleedRatio` |
| Menú ⋯ | ✔ | — | — |

**Regla: los problemas nunca se esconden en un menú.** Si algo está mal (socket caído, "no model server",
carril con problema, summaries atrasados, modelo remoto), aparece un `Banner` bajo la barra **y** un punto
`danger` sobre ⋯. El tiempo transcurrido es opcional (mejora): `último t visto + segundos desde su llegada`.

## Tarjeta de pista (`HintCard`)

- Siempre visible arriba en phone (hasta ~40 % del alto; scroll interno); primera tarjeta del lateral en desktop.
- Estados: **vacío** ("No hint yet." cursiva atenuada) · **escribiendo** (`writing…`, `aria-busy=true`) ·
  **completa** · **fallida** (tono `danger`, "failed") · una **cancelada desaparece** (comportamiento 2).
- Línea de meta: `trigger · mode · N ms to first token` (como hoy).
- `aria-live="polite"` (F8). El texto crece token a token sin animar.
- **Chips de estilo (F9)**: `conversational | technical | business` (etiquetas cortas en phone: talk/tech/biz).
  Valor inicial = `profile.mode` (F1); cambiarlos solo afecta **al botón Hint** (`hint.request {mode}`).
  Las pistas **automáticas** usan el modo de la sesión (`state.mode`, fijado por `session.config`); la UI lo
  dice en un `title`/ayuda: "Applies to the Hint button".
- Botón **Hint** (`variant="hint"`, `size="lg"`), deshabilitado si no está conectado o no hay sesión viva.
  En desktop muestra `Kbd Space`. `Space` (foco en `body`) hace lo mismo.
- Mejora opcional futura: botón *Cancel* usando `hint.cancel` (ya existe en el protocolo; la consola no lo usa).

## Transcripción (`TranscriptView`)

- Lista con **claves**: línea = `lane:seq`; nota en línea = `note-<id>`; partial = `partial-<lane>`.
  Solo se re-renderiza lo que cambia (nada de reconstruir toda la lista por evento).
- Fila de línea: etiqueta `THEM`/`YOU` (colores `them`/`you`) + texto. Partial: atenuado, cursiva, un partial por carril.
- Fila de nota en línea: fondo `note-soft`, texto `note`, etiqueta `NOTE m:ss`. Es **pulsable**: en desktop
  resalta y desplaza la nota correspondiente en el panel Notas (inverso del salto); en phone no hace nada.
- `role="log"`, `aria-live="polite"`, `lang` del perfil.
- **Pegado abajo** (comportamiento 11): `pinned` = a menos de 40 px del final. Si no está pegada y llegan
  líneas, aparece el chip **↓ Jump to live** (con el conteo de líneas nuevas) que vuelve al final y re-pega.
- Sin virtualización: una llamada de una hora son cientos a pocos miles de filas; las listas con clave bastan.
  (Medirlo en el dispositivo de menor gama antes de añadir complejidad.)

## Notas (`NotesPanel`) — R3

- Lista por `t` ascendente (orden de llegada = orden de `t` en la práctica), cada `NoteItem`:
  `m:ss` + texto + indicador "jump ↗". El elemento entero es un `<button>` (Enter/Espacio también saltan).
- **Salto a la transcripción (el requisito)**: al activar una nota
  1. si estamos en phone y la pestaña activa no es Transcripción, cambiar a **Transcripción**;
  2. esperar a que la vista sea visible (`await tick()`), `scrollIntoView({block:"center"})` sobre `#note-<id>`
     (respetando `prefers-reduced-motion`: sin animación suave);
  3. poner `pinned = false` (no se vuelve a arrastrar al final solo) y aplicar el **resaltado** de 1.4 s
     (anillo `accent` + fondo `accent-soft`, ver la maqueta); mostrar **↓ Jump to live**.
  Si la fila ya no existe (no debería), no hacer nada y no lanzar.
- **Vacío**: "Notes you type during the call show up here, and stay after it ends."
- **Export (R4)**: botón **Export notes (.md)** y **Copy** (solo si `navigator.clipboard` existe: requiere
  contexto seguro y por HTTP en LAN **no** está; sin él, solo descarga). Se exporta **en el cliente** desde
  el estado, así funciona con la grabación apagada. Formato (compatible con `render_markdown`):

```markdown
# Susurro notes (2026-12-13 14:48)

- [0:30] Two failed deploys: ask for the postmortem
- [1:06] MQTT bridge story went well, reuse it
```
  Nombre de archivo: `susurro-notes-YYYY-MM-DD-HHMM.md` (solo letras, dígitos, `-`).
  Este archivo se pasa tal cual a `bench/merge_notes.py --notes-file`, cuyo regex se amplía para aceptar
  `- [m:ss] texto` (F13, 08).
  Disponible también tras *Stop* (ver "Última sesión").
- Las notas **nunca se envían al modelo** (R4). Que el texto de ayuda lo diga: "Private. Not sent to the model."
- Fuera de alcance (A2): editar/borrar una nota. Si se quiere después: `note.edit`/`note.delete` en el protocolo
  y en `history.py` (`UserNote`), con compatibilidad de archivos grabados (`SCHEMA_VERSION = 3` en `history.py` ya tiene `user_notes`).

## Compositor (`Composer`)

Una sola fila fija abajo (con `safe-area`), cuyo destino depende de la pestaña:

| Pestaña activa | Campo | Envía |
|---|---|---|
| Transcripción, Notas | "Note to self…" + **Add** | `note.add {text}` (máx. 2000 caracteres) |
| Ask | "Ask about the call…" + **Ask** (+ **Cancel** si hay respuesta en curso) | `ask.request {question}` / `ask.cancel` |

En desktop los dos compositores son los campos de sus paneles (Notas en la columna de transcripción; Ask en
su pestaña). Reglas: `Enter` envía; vaciar el campo al enviar y **mantener el foco**; deshabilitado si no
está conectado o no hay sesión viva; `maxlength=2000`, contador visible desde 1800; `Escape` quita el foco.
La nota aparece cuando llega el evento `note` del servidor (una sola fuente de verdad, también para otras
consolas), no de forma optimista.

## Preguntas (`AskPanel`)

- Hilo (máx. 30 en pantalla, `MAX_ASKS`), cada `AskItem`: `Q ·` pregunta (atenuada) + respuesta en color `ask`
  (`pre-wrap`) + meta (`writing…` / `failed` / `cancelled` / `N ms to first token`).
- Una respuesta cancelada o fallida **se queda** (comportamiento 2). Error ⇒ tono `danger`.
- Cabecera del panel con la **memoria** (corrige F3): "Answers use N summaries of the earlier call" cuando
  `context.notes > 0`; si `context.compacting`, "summarizing…"; si `context.omitted`, **danger**: "Summarizing
  fell behind: answers don't see the oldest unsummarized lines." (mismo contenido que el `title` actual).

## "Última sesión" (tras Stop)

Al dejar de estar `live`, la vista vuelve a Inicio. Si `notes.length > 0` **o la sesión se grabó**, un `Card`
**Last session**: "N notes · m:ss–m:ss" con **Review** (solo si se grabó: abre `#/history/<id>`, 11),
**Export .md** y **Dismiss**. Las notas siguen en el servidor hasta el próximo *Start*
o hasta `notes.clear` (08). **Dismiss** llama a `notes.clear`. Antes de que *Start* las borre, si hay notas
sin exportar en este navegador, `ConfirmDialog`: "Your notes from the last session will be removed. Export
them first?" (Export & start / Start anyway / Cancel). "Sin exportar" = no se ha pulsado Export desde que llegó
la última nota.

## Stop

`ConfirmDialog` ("Stop the session?" · **Stop** `danger-solid`). Razón: es una acción costosa de deshacer en
vivo (cancela pista, pregunta y resumen; cierra la grabación) y está a un toque en el celular.

## Pantalla encendida y reconexión (celular dedicado)

- **Wake Lock** (D14): al entrar en `live`, `navigator.wakeLock?.request("screen")`; volver a pedirlo en
  `visibilitychange` si se perdió; liberarlo al salir de `live`. **Requiere contexto seguro**: por `http://IP-LAN`
  **no existe** `navigator.wakeLock`. Entonces: no fallar; mostrar una vez (descartable) en la hoja *Status*:
  "Your phone may lock the screen during the call. The console catches up when you reopen it. Keep the screen on
  in your phone's settings, or serve the console over HTTPS." (Servirla por HTTPS, p. ej. un proxy TLS como
  Tailscale Serve, **no está probado** aquí.)
- Si el celular se bloquea y la página se descarta, al volver arranca vacía y el core reenvía la sesión (ya
  implementado). Si solo se cortó el socket, aplica el dedupe (F12). Mientras el socket está caído: `Banner`
  "Reconnecting…" (o "Token refused…" con `linkText`), controles deshabilitados.
- Vibración al llegar una pista (`navigator.vibrate`) **no** se incluye por defecto (distrae en una reunión);
  si se quisiera, sería una opción en el menú, apagada por defecto.

## Criterios de aceptación (En vivo)

- [ ] A 360×740 la barra de estado cabe en **una** fila y la pista es visible sin tocar nada.
- [ ] Una nota escrita en phone aparece en la transcripción (en línea) **y** en la pestaña Notas con contador.
- [ ] Pulsar una nota (phone y desktop) lleva la transcripción a su fila, la resalta, y muestra **↓ Jump to live**.
- [ ] Tras *Stop* (grabación **apagada**) las notas siguen visibles en "Última sesión" y se exportan a `.md`.
- [ ] El `.md` exportado, pasado a `bench/merge_notes.py --notes-file`, coloca cada nota en su `m:ss`.
- [ ] `● rec audio` visible en phone y desktop mientras se graba audio; bajar la grabación en vivo no para la
      sesión ni las pistas.
- [ ] Un `transcript.final` repetido no duplica la línea. Una nota o pregunta repetida tampoco.
- [ ] El botón Hint con el chip `business` envía `hint.request` con `mode: "business"`; *Start* envía el
      `mode` del perfil (no "conversational" a ciegas).
- [ ] Con el socket caído, nada es operable y el aviso dice reconectando o token rechazado.
- [ ] `Space` en `body` pide una pista; en un input, no.
- [ ] Tema claro y oscuro: sin texto que falle los contrastes de `contrast-report.md`.
