# 09 · Arquitectura del frontend (Svelte + Tailwind)

## Stack

- **Svelte 5** (runes) + **Vite** + **TypeScript** (modo estricto) + **Tailwind CSS v4** (`@tailwindcss/vite`).
- **Sin SvelteKit, sin router, sin SSR, sin librería de estado** (D1).
- Pruebas: **Vitest** (unidades y el reducer) + las pruebas **Playwright en Python** existentes (e2e contra el
  core real, ya integradas en CI).
- Calidad: `svelte-check`, ESLint (`eslint-plugin-svelte`), Prettier (+ plugin de Tailwind).
- Dependencias: lo mínimo. **Prohibido** cargar nada de un CDN, fuentes web o analítica (principio 4).
  Versiones: las estables vigentes al implementar, fijadas en `package-lock.json` (no se fijan aquí números
  que no se han comprobado). Node LTS; declarar `engines` en `package.json`.
  **Una sola versión mayor de Node** en `.nvmrc`, `engines` y `actions/setup-node` (`node-version-file:
  .nvmrc`): CI compara el build commiteado byte a byte (`git diff --exit-code console/`), así que construir con
  otra mayor en local puede dar un diff falso. La máquina del dueño tiene Node v26.3.0 (comprobado el
  2026-12-13); si es LTS en ese momento, usar 26.

## Estructura

```
web/                         ← NUEVO. Fuente de la consola
  package.json  vite.config.ts  svelte.config.js  tsconfig.json  eslint.config.js
  index.html                 # script inline de tema (03), <meta viewport viewport-fit=cover>
  src/
    main.ts  App.svelte  app.css          # app.css = tokens/theme.css (+ base)
    lib/
      protocol.ts            # tipos de TODOS los eventos y comandos (espejo de core/protocol.py)
      state.ts               # reducer puro: apply(state, event)  ← port de console/state.js
      state.test.ts          # port de los tests de "view model" (ver abajo)
      store.svelte.ts        # envoltorio $state del reducer + estado de UI (view, sheet, pinned…)
      socket.ts              # conexión, reconexión, send tipado
      view.ts                # vista por hash (02)
      theme.ts               # System/Light/Dark (03)
      wakelock.ts            # best-effort (04)
      notes-export.ts        # markdown de notas (04) + test
      profile-size.ts        # preamble en cliente, estimación de tokens, umbrales (05) + test
      models-form.ts         # validación y (de)serialización de los espacios (06) + test
      format.ts              # clock(), fechas, dBFS
      review.ts              # línea actual por tiempo, marcas del timeline, búsqueda, enlaces [m:ss] (11) + test
      player.ts              # <audio> + Web Audio (solo/mute por carril), degradación sin AudioContext (11)
      i18n/en.ts  i18n/index.ts   # catálogo y t()
    components/ui/           # Button, Pill, Meter, Tabs, Sheet, … (03)
    features/
      shell/  live/  profiles/  models/  audio/  history/  review/   # review = 11
console/                     ← SALIDA compilada, COMMITEADA (D2). La sirve el core
tokens/  tools/              ← de este paquete: tokens.json, theme.css, check_contrast.py
```

### Build

- `vite.config.ts`: `base: "./"`, `build.outDir: "../console"`, `emptyOutDir: true`, sin sourcemaps en el
  commit, `build.target` = navegadores modernos (iOS Safari 15+/Chrome reciente; **decidir y documentar** el
  mínimo, y no usar nada que no soporten).
- `npm run build` ⇒ `console/index.html` + `console/assets/*` (nombres con hash). El `index.html` viejo, `app.js`,
  `state.js`, `console.css` se **eliminan** en el mismo PR que añade la consola nueva.
- **Dev**: `npm run dev` con `server.proxy` para `/console` → `ws://127.0.0.1:8723` (`ws: true`). Abrir
  `http://localhost:5173/?token=<token>` con el core corriendo. La consola usa `location.host`, así que el proxy
  es lo que hace que el WebSocket llegue al core.
- **CI** (añadir a `.github/workflows/tests.yml`, antes de pytest): `setup-node`, `npm ci`, `npm run check`
  (svelte-check), `npm test` (Vitest), `npm run build`, y `git diff --exit-code console/` (el build commiteado
  coincide con la fuente). Después, el `pytest` existente contra `console/`.

## Estado

- `state.ts` conserva la **forma** del reducer (`apply(state, event) → state`, sin DOM, sin tiempo, sin sockets)
  y su `EMPTY`/`initial()` con `structuredClone`. Cambios sobre el actual: 04 (notas persisten, dedupe de líneas)
  y los eventos nuevos (`models`, `models.check`, `preamble`, `notes`, `profiles` con `chars`).
- `store.svelte.ts` expone `app` (estado del protocolo) con `$state.raw` (el reducer devuelve objetos nuevos;
  no hace falta proxy profundo) y estado de UI aparte. **`levels` va en su propio store** (comportamiento 8): un
  evento a 10 Hz no debe invalidar la transcripción.
- Derivados (`timeline`, `laneHealth`, `sourcesFor`, `probeView`, `medianLatency`, `meterPercent`, `meterZone`,
  `bleedStep`, `linkText`, `clock`, `speaker`, `pendingAsk`, `reasonText`) se portan **tal cual**, como funciones
  puras exportadas de `state.ts` y usadas con `$derived`.
- Los **tipos** (`protocol.ts`) son uniones discriminadas por `type`. Test de deriva (Python, estilo del repo):
  `tests/test_console_protocol_sync.py` lee `web/src/lib/protocol.ts` y comprueba que los nombres de eventos y
  comandos coinciden con `core/protocol.py` (`_COMMAND_FIELDS` y los constructores de eventos). Es la misma
  idea que `test_docs_match_code.py`: lo que se desincroniza sin avisar, se prueba.

## Listas, rendimiento y actualización fina

- Listas con `{#each … (key)}`: línea = `lane:seq`; nota = `id`; ask = `id`; sesión = `session_id`.
- **No** reconstruir un `<select>` bajo un desplegable abierto (comportamiento 8): con claves y opciones
  derivadas de un valor estable, Svelte no recrea las opciones que no cambian.
- Los campos del editor se rellenan **una vez por perfil cargado**: un `$effect` con guarda por referencia de
  `state.editing` (como `loadedProfile` hoy), no un `$derived` que reescriba el valor.
- Medir en el dispositivo más modesto antes de virtualizar la transcripción (04).

## Selectores de pruebas: de `id` a `data-testid`

`tests/test_console.py` selecciona por `id`. Para que el port sea **mecánico**, cada control que siga existiendo
recibe `data-testid` con **el mismo nombre que su `id` actual** (`start`, `profile`, `hint-button`, `hints-auto`,
`stop`, `edit`, `new`, `history`, `audio`, `note-input`, `note-button`, `ask-input`, `ask-button`, `ask-cancel`,
`hint-body`, `hint-meta`, `session-pill`, `lane-mic`, `lane-far`, `recording-pill`, `latency-pill`, `link-pill`,
`model-pill`, `context-pill`, `bleed-down`, `bleed-up`, `bleed-value`, `editor-label|language|mode|resume|role|notes|save|close|status`,
`history-list`, `history-empty`, `export-text`, `export-download`, `audio-mic`, `audio-far`, `audio-probe`,
`audio-probe-text`, `audio-probe-use`, `audio-sources`, `errors`, `transcript`, …). Helper en los tests:
`tid = lambda name: f'[data-testid="{name}"]'`. Lo que **cambia** de verdad (pestañas, hojas, navegación por
hash, confirmaciones de Stop/borrar, modo claro/oscuro) lleva pruebas nuevas.

### Cómo portar `tests/test_console.py` (92 pruebas)

| Clases | Qué prueban | Destino |
|---|---|---|
| `TestViewModel`, `TestHistoryViewModel`, `TestLatencyViewModel`, `TestQuestionViewModel`, `TestNotesViewModel`, `TestProbeText` (y las de reducer dentro de otras) | El reducer **importando `./state.js` en el navegador** (`page.evaluate(import('./state.js'))`) | **Vitest** en `state.test.ts`, mismos nombres y mismos eventos de entrada. Con el build, `state.js` **ya no se sirve** como módulo suelto |
| `TestConsolePage`, `TestProfilePicker`, `TestProfileEditor`, `TestSessionHistory`, `TestFirstProfile`, `TestLostConnection`, `TestRefusedToken`, `TestModelStatusIndicator`, `TestQuestionPage`, `TestBleedControl`, `TestAudioPanel`, `TestNotesAndAutoHintsPage` | La página real contra un core real | **Playwright en Python**, con `data-testid`; cambiar solo lo que la nueva UI cambia (p. ej. el editor ya no es un panel en la misma página) |
| `TestStaticServing` | Que el core sirve los archivos | Actualizar a los nombres de `console/` nuevo (`index.html`, `assets/…`) |

Regla: **no se borra ninguna prueba sin sustituirla por una equivalente** y el PR lista el mapa
"prueba vieja → prueba nueva". Esas pruebas codifican los 18 comportamientos de `00-contexto.md`.

## Accesibilidad y calidad en CI

- `svelte-check` sin advertencias de a11y (las reglas `a11y-*` de Svelte son errores, no avisos).
- Prueba Playwright de teclado: Tab recorre Start → Hint → pestañas; `Space`/`Escape` como en 04.
- (Opcional) `axe-core` en Playwright sobre Inicio, En vivo, Perfiles y Modelos, en claro y oscuro.
