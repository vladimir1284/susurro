# 02 · Arquitectura de información, navegación y wireframes

## Dos modos

| | **Preparar** (sesión `idle` o `configured`) | **En vivo** (sesión `live`) |
|---|---|---|
| Para qué | Dejar todo listo y comprobado | Leer la pista, ver lo dicho, tomar notas, preguntar |
| Qué hay | Inicio (checklist + Start), Perfiles, Modelos, Audio, Historial | Pista, Transcripción, Notas, Preguntas, Stop, auto-hints, estado |
| Qué NO hay | — | Editar perfiles, cambiar de perfil, cambiar modelos (bloqueados: invalidan la caché del prompt) |
| Audio | Pantalla completa | **Hoja** (sheet) "Audio & speakers" accesible desde el menú: se usa a media llamada (bleed, cambiar micrófono) |

El modo lo decide `state.session` (`live` ⇒ En vivo). No hay forma de "entrar" a En vivo sin *Start*.

## Mapa de pantallas

```
Preparar                                   En vivo
├─ Inicio (checklist + Start)  #/          ├─ Live  #/live
├─ Perfiles  #/profiles                    │    ├─ hoja: Audio & speakers
│    └─ Editor  #/profiles/<id>            │    └─ hoja: Status (modelos, latencia, summaries)
├─ Modelos   #/models                      └─ (menú: tema, ayuda)
├─ Audio     #/audio
└─ Sesiones  #/history
     └─ Revisión #/history/<session_id>   (transcripción + notas + audio + análisis; ver 11)
```

- Estado de vista en el **hash** (`#/profiles/…`), implementado a mano (~40 líneas, sin librería de rutas).
  Razón: en Android el botón *atrás* debe cerrar la pantalla/hoja, no salir de la página; y el `?token=`
  (query) **no se toca**.
- Si la sesión pasa a `live`, la vista salta a `#/live` (también al reconectar a media sesión). Si deja de
  ser `live`, vuelve a `#/` y aparece el card **Última sesión** (si hay notas; ver 04).
- Las hojas y diálogos también empujan una entrada de historial (cierran con *atrás* y con `Escape`).

## Breakpoints (mobile-first, Tailwind por defecto)

| Rango | Nombre | Navegación Preparar | Layout En vivo |
|---|---|---|---|
| `< 640px` | **phone** | Barra inferior (Inicio · Perfiles · Modelos · Audio · Sesiones) | Una columna: pista arriba + pestañas |
| `640–1023px` | **tablet** | Barra inferior o riel izquierdo colapsado | Dos columnas: transcripción · lateral 320 px (pista + pestañas Notas/Preguntas) |
| `≥ 1024px` | **desktop** | Riel izquierdo (iconos + etiqueta) | Dos columnas: transcripción · lateral 420 px |

Reglas transversales: objetivos ≥ 44 px; `env(safe-area-inset-*)` en barras fijas; contenido sin scroll
horizontal hasta 320 px de ancho; zoom del 200% sin perder funciones; `100dvh`; paneles largos **dentro**
de sus contenedores con scroll propio (la página no scrollea en En vivo).

## Pantalla: Inicio (Preparar)

Objetivo: que quien llegue sepa **si puede empezar y qué falta**, sin abrir nada más.

```
┌─────────────────────────────────────────────┐
│ Susurro            [idle]      ● rec   ◐ ⋯  │  AppBar
├─────────────────────────────────────────────┤
│ ┌─ Última sesión ─────────────────────────┐ │  si hay notas retenidas o se grabó
│ │ 3 notes · 14:02–14:48 [Review][Export][✕]│ │  Review solo si se grabó (11)
│ └──────────────────────────────────────────┘ │
│ Profile                                      │
│ ┌──────────────────────────────────────────┐ │
│ │ Choose a profile…                    ▾   │ │  nunca preseleccionado
│ └──────────────────────────────────────────┘ │
│ es · business · ~1.2k tokens   [Edit] [New]  │
│                                              │
│ Readiness                                    │
│  ✓ Speech   whisper.cpp · 127.0.0.1:8081     │  → toca = Modelos
│  ✓ Hints    gemma-4-E2B · 127.0.0.1:8080     │
│  ○ Questions  same as hints                  │
│  ✓ Audio    mic ▮▮▯▯  far ▮▮▮▯               │  → toca = Audio
│  Record  ( off │ transcript │ audio )        │  por sesión, default del toml (11, D15)
│                              [Test models]   │  models.check
│ ┌──────────────────────────────────────────┐ │
│ │               Start                      │ │  deshabilitado sin perfil
│ └──────────────────────────────────────────┘ │
├─────────────────────────────────────────────┤
│  Home  Profiles  Models  Audio  History      │  barra inferior (phone)
└─────────────────────────────────────────────┘
```

- `Readiness` usa `state.stt`, `state.llm` (`unknown` hasta que algo habló con el servidor de modelos:
  se muestra como "not tested yet" + botón **Test models**), `devices.lanes`, `recording`.
- **Record** es un `SegmentedControl` (11): manda `record` en `session.config`. Bloqueado (con el valor del toml
  y una línea que lo explica) si el core dice `record_from_console = false`. Con `audio`, debajo: espacio libre
  y "~230 MB per hour" (estimación aritmética).
- Cada fila problemática lleva **una frase de qué hacer** (reutiliza los textos de `laneHealth`,
  `reasonText`, y los de `core/check.py`).
- *Start* envía `session.config` y `session.start` (como hoy) con **`mode: profile.mode`** (F1).
- Si no hay perfiles (instalación nueva): el selector se sustituye por un estado vacío con **New profile**
  y plantillas de arranque (ver 05).

## Pantalla: En vivo

### Phone
```
┌─────────────────────────────────────────────┐
│ [live 12:41] ●mic ●far  ● rec           ⋯   │  StatusBar (1 fila, sin wrap)
├─────────────────────────────────────────────┤
│ ┌─ Hint ────────────────────────────────┐   │
│ │ Ask what happens on a retry storm      │   │  HintCard: 20 px, color hint,
│ │ before you propose the queue…          │   │  máx ~40 % de alto, scroll propio
│ │ auto · technical · 280 ms              │   │
│ │ (talk)(tech)(biz)             [ Hint ] │   │  chips de estilo + botón (≥44 px)
│ └────────────────────────────────────────┘   │
│  Transcript │ Notes ③ │ Ask                  │  Tabs (con contador de notas)
│ ─────────────────────────────────────────── │
│ THEM  So the main concern is…                │
│ YOU   Right, we would use acknowledgements…  │
│ NOTE 0:30  Two failed deploys: ask…          │  fila de nota en línea
│ THEM  and about the rollback plan, do you…   │  partial, atenuado/cursiva
│                          [ ↓ Jump to live ]  │  solo si el lector subió
├─────────────────────────────────────────────┤
│ [ Note to self…                    ] [ Add ] │  Compositor (según la pestaña)
└─────────────────────────────────────────────┘
```
Menú `⋯`: Audio & speakers · Status (modelos, latencia mediana, summaries) · Auto hints on/off ·
Theme · **Stop** (con confirmación de un toque extra: parar una sesión viva por error es caro).

### Desktop / tablet
```
┌────────────────────────────────────────────────────────────────────────────┐
│ Susurro [live 12:41] ●mic ●far 312 ms ● recording    auto hints:on Audio Stop│
├───────────────────────────────────────────────┬────────────────────────────┤
│ Transcript                                    │ ┌─ Hint ──────────────────┐ │
│  THEM  So the main concern…                   │ │ Ask what happens on a… │ │
│  YOU   Right, we would use…                   │ │ (talk)(tech)(biz) [Hint]│ │
│  NOTE 0:30 Two failed deploys…   ◀── clic ─┐  │ └─────────────────────────┘ │
│  THEM  …                                    │  │  Notes ③ │ Ask             │
│                                             │  │ ┌────────────────────────┐ │
│                                             └──│─│ 0:30 Two failed…  jump │ │
│                                                │ │ 1:06 MQTT bridge…      │ │
│                                                │ └────────────────────────┘ │
│                                                │  [Export notes (.md)]      │
│ [ Note to self…                      ] [ Add ] │  (compositor de la pestaña)│
└───────────────────────────────────────────────┴────────────────────────────┘
```

## Pantallas de Preparar: resumen

- **Perfiles**: lista de tarjetas (etiqueta, idioma, modo, tamaño, advertencia si es grande) + New.
  Editor: pantalla completa en phone, página en desktop. Ver **05**.
- **Modelos**: tres espacios (Speech, Hints, Questions & summaries), cada uno con estado, "Connect/Edit",
  **Test**. Ver **06**.
- **Audio**: lo de hoy (selector por carril, medidor, "Find my microphone", todas las fuentes), restyle. Ver **07**.
- **Sesiones** (antes "Historial"): lista de sesiones grabadas con duración y audio; abrir abre la
  **Revisión** (una línea de tiempo con transcripción, notas, audio y análisis). Ver **07** y **11**.

## Navegación y atajos

| Dónde | Atajo | Acción |
|---|---|---|
| En vivo, foco en `body` | `Space` | `hint.request` con el estilo activo (conservar) |
| Cualquier input | `Escape` | quitar foco (devuelve `Space`) (conservar) |
| En vivo | `N` (opcional) | foco al compositor de notas |
| Hojas/diálogos | `Escape`, *atrás* | cerrar |
