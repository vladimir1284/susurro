# 01 · Requisitos, decisiones y supuestos

## Requisitos del dueño (con su origen)

| ID | Requisito | Fuente |
|---|---|---|
| R1 | Preparar un **sistema de diseño** para la consola. Debe funcionar en **PC y en vista móvil**. | pedido inicial |
| R2 | El celular es **solo para Susurro**; la llamada ocurre en otra PC. | aclaración |
| R3 | Las notas manuales deben verse **en la transcripción y también en un panel aparte**. En el panel, **clic en una nota mueve la transcripción a ese momento**. | pedido + respuesta 1 |
| R4 | Las notas son **para el dueño, para después de la reunión**; **no van al LLM por ahora**, pero deben **llegar como contexto a la "etapa final"** (ver A1). | respuesta 2 |
| R5 | La interfaz de **perfiles** es importante: hoy no está clara. Sí a **duplicar y borrar**, sí a un **indicador de tamaño del contexto**. | pedido + respuesta 3 |
| R6 | La configuración de **modelos** debe ser **editable** (hoy es rígida), y a la vez **simple para alguien más**: una forma sencilla de indicar dónde están sus modelos. | pedido + respuesta 4 |
| R7 | **Svelte + Tailwind**, **modo claro y oscuro**. | aclaración |
| R8 | Se puede tocar **todo lo necesario** (core incluido). Este entregable es **solo la especificación** para que otro agente implemente. | respuesta 5 |
| R9 | **Grabar el audio de la reunión desde la interfaz.** | 2026-12-13 |
| R10 | Una **vista de las conversaciones pasadas** para navegar **transcripción, notas y audio sobre la misma línea de tiempo**. | 2026-12-13 |
| R11 | Hacer el **análisis posterior a la reunión desde la consola**. | 2026-12-13 |

## Decisiones tomadas en esta especificación

Cada una trae su razón y qué la haría cambiar. Si alguna no te convence, cámbiala **antes** de implementar.

**D1 · Svelte 5 (runes) + Vite + TypeScript + Tailwind v4, sin SvelteKit ni router.**
La consola es una SPA estática que el core sirve tal cual. SvelteKit añadiría adaptador, SSR y rutas que
no se usan. Se cambiaría si se quisiera multi-página o SSR (no hay razón hoy).

**D2 · Fuente en `web/`, salida compilada **commiteada** en `console/`.**
Hoy `git clone && pip install -e . && susurro-core` funciona sin Node, y eso es el camino de la guía
"getting started". Commitear el build mantiene eso; CI verifica que `console/` coincide con el build
(`npm run build && git diff --exit-code console/`). Alternativa: no commitear y exigir Node a todo usuario,
o publicar el build solo en releases. Se cambiaría si el ruido de diffs de artefactos molesta.

**D3 · Conservar la arquitectura del reducer puro.** `state.js` se porta a `lib/state.ts` (misma forma:
`apply(state, event)`), con tests Vitest, y un envoltorio de store Svelte. Es lo que hace testeable lo
difícil (partials, cancelaciones, reconexión). No se reescribe la lógica: se porta y se amplía.

**D4 · Temas: `system` por defecto, con selector manual (Sistema / Claro / Oscuro).**
Preferencia en `localStorage` dentro de `try/catch` (puede estar vacío o lanzar), aplicada con
`<html data-theme>` por un script inline *antes* del primer pintado (sin parpadeo). Colores solo por
**tokens semánticos** (`bg-surface`, `text-fg`…), nunca hex en componentes ni `dark:` para colores.
El oscuro es la paleta actual del proyecto; el claro es nuevo y está validado por contraste
(`tokens/contrast-report.md`).

**D5 · Dos modos de aplicación: *Preparar* y *En vivo*.** Hoy están mezclados en un header. En Preparar se
configura (perfil, modelos, audio, historial); En vivo solo lo que se usa durante la llamada.
Detalle en 02.

**D6 · Móvil en vivo: la pista siempre visible arriba; pestañas Transcripción / Notas / Preguntas;
compositor inferior según la pestaña.** Razón: el celular es el dispositivo "de reojo" (R2) y la pista es
lo que se lee de un vistazo. Las acciones primarias van abajo (zona del pulgar).

**D7 · Las notas sobreviven a *Stop* hasta el próximo *Start*** (servidor y consola) y se pueden
**exportar a `.md` en el cliente** sin depender de que la grabación esté activa. Razón: F2 + R4. El card
"Última sesión" en Preparar las muestra. El archivo exportado sigue el formato de `render_markdown`
(`- [m:ss] texto`), para que cualquier etapa posterior lo lea igual. **Corrección (F13):** la etapa que
ya existe (`bench/merge_notes.py --notes-file`) no lee ese formato; se amplía su regex para aceptar
`- [m:ss] texto` además de `m:ss texto` (08), en vez de exportar un formato peor para leer. Matiz: sin
grabación, las notas retenidas no tienen transcripción guardada con la cual cruzarse; con R9 (grabar desde la
consola) ese caso deja de ser el normal.

**D8 · Configuración de modelos: overlay JSON editable + `core.toml` como base.**
La UI **nunca reescribe `core.toml`** (perdería comentarios, que aquí son documentación). Escribe un
overlay en `$XDG_STATE_HOME/susurro/models.json` (mismo patrón que `devices.json`), con permisos `0600`
(puede contener `api_key`) y escritura atómica (patrón de `ProfileStore.save`). Precedencia:
**CLI > overlay > `core.toml` > defaults**. Solo se aplica **con la sesión no viva**. Detalle en 06 y 08.

**D9 · Seguridad de modelos: el endpoint remoto exige confirmación explícita y se señala siempre.**
Con el token cualquiera podría apuntar `base_url` a un servidor externo y desviar transcripciones, lo
contrario de la promesa del proyecto. Mitigación (en el **core**, no solo en la UI): clasificar el host
(local / remoto), exigir `confirm_remote: true` para guardar uno remoto, mostrar un pill permanente
"remote model" y permitir bloquear la edición con `[server] models_editable = false`.

**D10 · Tamaño del perfil = caracteres exactos + tokens estimados, contra un presupuesto calculado por el
core** a partir de la configuración (`context_tokens` y los `memory_*`). Los umbrales son **estimaciones
rotuladas**, no mediciones (regla del proyecto).

**D11 · El estilo de pista (`mode`) por defecto sale del perfil**, con chips para cambiarlo por pista.
Se elimina la coerción de `?mode=` a "conversational" (F1); `?mode=` solo se respeta si está presente.

**D12 · Nomenclatura de interfaz** (corrige F3): **Notes** = notas manuales del usuario (siempre privadas,
nunca al modelo). La memoria del asistente se llama **Summaries** (`memory: 2 summaries`). Las secciones del
perfil se llaman **Background**, **This session** y **Standing notes** (las claves en disco siguen siendo
`resume`, `role`, `notes`; **no cambia el formato de archivo**).

**D13 · Cadenas de la UI en inglés, centralizadas en un catálogo** (`lib/i18n/en.ts` + `t()`), igual que hoy
(los tests existentes buscan texto en inglés). Añadir español después es un archivo nuevo, no una
reescritura. (Ver A4.)

**D14 · Pantalla encendida (Wake Lock) como mejora *best-effort*** en vivo. Ver riesgo R-1 en 10.

**D15 · La grabación se elige por sesión desde la consola, apagada por defecto** (R9). Niveles `off`,
`transcript`, `audio`; el default sale del toml (`[session] record`, `record_audio`), se puede **bajar** en vivo
sin parar (consentimiento) y subir a `audio` una vez. `[session] record_from_console = false` lo bloquea. La
consola nunca reescribe `core.toml`. Detalle en 11. Se cambiaría si se quisiera grabar siempre audio sin
preguntar (contradice el principio de privacidad del proyecto).

**D16 · El audio se guarda como dos WAV mono en el reloj de la sesión** (`sessions/<id>.audio/{mic,far}.wav`),
escritos por el core en la posición `timestamp_us` de cada trama. Razón: es el formato que ya leen
`offline_transcribe`, `replay_call` y `merge_notes`, y la posición en el archivo **es** `t`, así que no hay
desfase que estimar (F14). Coste: ~230 MB/h (aritmética, no medición). Se cambiaría a Opus si el disco
molesta y se verifica la reproducción en Safari.

**D17 · La revisión es una pantalla con un solo reproductor y una sola línea de tiempo** (R10). El core
sirve un WAV estéreo compuesto al vuelo (mic izquierda, far derecha) con `Range`; solo/mute por carril con Web
Audio sin decodificar el archivo. Clic en línea o nota = salta el audio; el audio en marcha arrastra la
transcripción. Detalle en 11.

**D18 · El análisis posterior es un repaso con el modelo de preguntas, a petición y solo sin sesión viva**
(R11, R4). Produce Decisions / To do / Open questions con marcas `[m:ss]` enlazadas y origen
(nota / transcripción / ambos). Las notas manuales llegan al modelo **solo** aquí y solo cuando el usuario pulsa
el botón. La retranscripción offline desde la consola queda para después (R11c en 11).

## Supuestos que conviene confirmar (el agente puede avanzar con el valor por defecto)

- **A1 · "Etapa final". Resuelto (2026-12-13).** Existe: `bench/offline_transcribe.py` +
  `bench/merge_notes.py` → `review.md`, usado en la reunión del 2026-11-30 (00, "Lo que ya existe después de la
  llamada"). Lo que el dueño quiere es hacerla **desde la consola**: R11, D18 y 11.
- **A2 · Editar o borrar una nota** queda **fuera de alcance** (el protocolo es *append-only*: solo
  `note.add`). Se anota como mejora futura en 04.
- **A3 · Los colores claros** son propuesta nueva: confirmar que te gustan viendo `preview/index.html`.
- **A4 · UI solo en inglés por ahora** (D13).
- **A5 · No hay PWA instalable** (requiere contexto seguro; por HTTP en LAN no aplica).
