# 07 · Audio, historial y estructura común (shell)

Son funciones que **ya existen**: aquí se rediseñan sin cambiar el protocolo (salvo lo indicado en 08).

## Audio (`#/audio`, y hoja "Audio & speakers" en vivo)

Funcionalidad actual a conservar (`renderAudio`, `renderMeters`, `renderProbe` en `app.js`; `laneHealth`,
`sourcesFor`, `probeView`, `reasonText` en `state.js` — **se portan tal cual** a TS con sus tests):

- Un selector por carril: **mic** (`input`s; opción "— not captured here —") y **far** (`monitor`s; además
  "Follow the call (auto)"). Marcas por opción: `recommended`, `default`, `plays: <apps>`.
- Medidor por carril (peak en dBFS, marca objetivo −12) + lectura numérica; el medidor **mini** de la barra
  de estado sigue visible con el panel cerrado. Rojo si hay problema (`laneHealth().problem`: fuente
  perdida, ocupada por `susurro-capture`, ceros digitales, DC, "nothing to follow").
- Nota por carril con la recomendación del core (`Try <fuente> (<motivo>)`).
- **Find my microphone** (`devices.probe`): *listening* → *heard on X* (+ **Use it** si difiere) → *silent*.
- Desplegable **All sources**: todas las fuentes con su medidor, "default", "plays", "in use".
- `devices.open` **solo mientras el panel está abierto** (mide todas las fuentes 10 Hz); `devices.close` al
  cerrarlo; reenviar `devices.open` al reconectar si seguía abierto. El panel lo abre el usuario, nunca un evento.
- Con `state.devices === null` (el core no captura dispositivos: los carriles vienen de `susurro-capture`) la
  pantalla muestra un `EmptyState`: "This core doesn't capture audio itself. Lanes come from `susurro-capture`
  on the machine hosting the call." (hoy el botón Audio simplemente se oculta).
- **Bleed** (`speakers ×N [−] [+]`): pasos `[0,1,1.5,2,3,4,6,8]` (`bleedStep`); en la hoja en phone, compacto
  en la barra de desktop. Texto de ayuda actual: "Raise it when what the speakers play shows up as your words.
  Too high also drops your own quiet words."

Restyle: `Meter`, `LaneIndicator`, `Select` y `Field` de 03. En phone: lista vertical, selector a ancho
completo, medidor y lectura debajo (como `#audio-panel .audio-lane` hoy). Esta pantalla se usa **desde el
celular** con el audio en otra PC, así que los medidores deben seguir fluidos a 10 Hz sin re-renderizar el
resto (store `levels` aparte).

## Sesiones (`#/history`) y revisión (`#/history/<id>`)

**Reemplazado por 11** (R9–R11). Lo que se conserva de la pantalla actual:

- Lista más reciente primero; **Delete** en dos pasos (comportamiento 10).
- Vacío: grabando → "Nothing recorded yet."; sin grabar → "Recording is off. Choose *transcript* or *audio*
  under Record on Home." (antes remitía a `core.toml`; ahora se elige en la consola, D15).
- **Download** del Markdown (`session.export`, `susurro-<id>.md`, Blob) sigue disponible dentro de la revisión.
- El indicador `● rec` es global (barra de estado y AppBar), no depende de esta pantalla.

## Estructura común (shell)

| Pieza | Comportamiento |
|---|---|
| `AppBar` | Título "Susurro", pill de sesión, `● recording`, selector de tema, menú. En Preparar muestra la navegación (riel o barra inferior, 02) |
| `Banner` de enlace | `!state.connected`: "Reconnecting…" (reintento 1 s) o, con `refused`, el texto de `linkText(state, hasToken)` (reintento 5 s). Todo lo demás, deshabilitado |
| `ErrorStack` | Últimos 5 `error {code, detail}` como `{code}: {detail}` (como `#errors`), descartables. Con `role="status"` |
| Hojas y diálogos | Un solo `SheetHost`/`DialogHost` en `App.svelte`; empujan historial (atrás/`Escape` cierran), foco atrapado y devuelto |
| Vista por hash | `lib/view.ts`: `#/`, `#/live`, `#/profiles`, `#/profiles/<id>`, `#/models`, `#/audio`, `#/history`, `#/history/<id>` (revisión, 11). El `?token=` no se toca |
| Reconexión | `lib/socket.ts`: `wss` si la página es `https`, `ws` si no; reintento 1 s (5 s si `1008`); `devices.open` reenviado si hacía falta; el store recibe `{type:"connection"}` |
| Parámetros de URL | `?token=`, `?profile=` (preselecciona), `?language=` (solo para el perfil en blanco), `?mode=` (solo si presente) |
| Tema | Selector System/Light/Dark en el menú (03) |

### Primera ejecución (para "alguien más")

Si no hay perfiles: Inicio muestra el paso **1 · Create a profile** y el paso **2 · Connect your models**
(enlace a Modelos) antes de *Start*. Sin esto, la primera impresión es un *Start* deshabilitado sin explicación.
Un core con backends `fake` (el de `getting-started` sin modelos) se indica con un `Banner` neutro "Running with
demo backends: nothing is really transcribed" cuando `stt`/`llm` son `fake` (el evento `models` lo dice).
