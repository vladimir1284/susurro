# 03 · Sistema de diseño

Fuente de verdad de color: `tokens/tokens.json` → `tools/check_contrast.py --write` genera
`tokens/theme-vars.css` y `tokens/contrast-report.md`. Entrada de Tailwind v4: `tokens/theme.css`
(se copia a `web/src/app.css`). Vista previa de la dirección: `preview/index.html` (maqueta desechable, no es
la implementación).

## Principios (en orden de prioridad cuando chocan)

1. **Legible de reojo.** La pista es lo único que se lee mirando a otro lado: es el elemento más grande y el
   de mayor contraste; nada compite con ella.
2. **Estados que no mienten.** Un control que no hará nada está deshabilitado; un socket caído se dice; un
   modelo caído se dice; grabar se dice **siempre**. (El proyecto aprendió esto por las malas: 108 pistas
   vacías, un carril de ceros sin que nadie lo notara.)
3. **Una mano, sin mirar.** Objetivos ≥ 44 px, acciones primarias en la zona del pulgar, sin gestos obligatorios.
4. **Local-first también en el front.** Sin CDN, sin webfonts, sin analítica, sin llamadas a terceros.
5. **El color nunca es la única señal.** Cada estado de color lleva texto o forma (●/○, "failed", "writing…").

## Tokens de color (semánticos)

Los componentes usan **solo** estas utilidades (definidas en `theme.css`); no hex, no `dark:` para colores.

| Grupo | Utilidades | Uso |
|---|---|---|
| Superficies | `bg-canvas` `bg-surface` `bg-surface-2` `bg-raised` | página · barras y tarjetas · inputs/insets · botones secundarios |
| Líneas | `border-line` `border-line-strong` | divisores decorativos · bordes de **controles** (≥3:1, WCAG 1.4.11) |
| Texto | `text-fg` `text-muted` | principal · secundario (≥4.5:1 sobre las 3 superficies) |
| Acento (acción primaria) | `accent` `accent-soft` `accent-solid` `accent-on-solid` | enlaces, foco, botón primario, pestaña activa |
| Hablantes | `them` `them-soft` `you` `you-soft` | carril `far` = "them", carril `mic` = "you" |
| Pista | `hint` `hint-soft` `hint-solid` `hint-on-solid` | tarjeta de pista y botón **Hint** (ámbar) |
| Preguntas | `ask` `ask-soft` | respuestas del asistente (violeta) — nunca se confunden con una pista |
| Notas | `note` `note-soft` | notas manuales (verde) |
| Peligro | `danger` `danger-soft` `danger-solid` `danger-on-solid` | errores, `● recording`, Stop, borrar |

Alias semánticos (no son tokens nuevos): **ok** = `them`, **warn** = `hint`.

Valores (claro / oscuro) y ratios de contraste: `tokens/contrast-report.md` (**0 fallos** al generarse).
El oscuro es la paleta que la consola ya usa (`console.css :root`), salvo `fg-muted` (`#7f8899` → `#8b93a5`: el
original ya pasaba 4.5:1 (4.61 sobre `surface-2`), se subió solo para ganar margen en texto de 12 px) y los bordes
de control (`line-strong`, nuevo). Si se cambia un color:
editar `tokens.json`, ejecutar `python3 tools/check_contrast.py --write`, y el comando debe terminar en 0.

Colores de estado de los **medidores** (`Meter`): `quiet` → `muted`, `ok` → `them`, `clip` → `danger`;
la marca objetivo (−12 dBFS) → `hint`. Rango −60…0 dBFS, como hoy (`METER_FLOOR_DB`, `METER_TARGET_DB`).

## Cambio de tema (theme switching)

- Tres opciones: **System** (por defecto) · **Light** · **Dark**. Guardado en `localStorage["susurro.theme"]`
  (`"light"|"dark"`; ausente = system), siempre en `try/catch`.
- Script **inline en `<head>`**, antes del CSS, para no parpadear. Si algo falla, el respaldo es `dark`
  (el comportamiento actual):

```html
<script>
(function () {
  try {
    var saved = localStorage.getItem("susurro.theme");
    var dark = matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = saved === "light" || saved === "dark" ? saved : dark ? "dark" : "light";
  } catch (e) { document.documentElement.dataset.theme = "dark"; }
})();
</script>
```
- En modo System, `lib/theme.ts` escucha `matchMedia(...).onchange` y actualiza `data-theme`.
- `<meta name="color-scheme" content="dark light">` y `<meta name="theme-color">` (se actualiza con el tema).
- Probar **cada pantalla en ambos temas** (ver matriz en 10). Capturas de ambos temas en el PR.

## Tipografía

Fuentes del sistema (`font-sans`, `font-mono`), sin webfonts.

| Token | Tamaño | Uso |
|---|---|---|
| `text-meta` | 12 px | pills, marcas de tiempo, líneas de meta, etiquetas en mayúsculas (`tracking-wider uppercase`) |
| `text-small` | 14 px | texto secundario, ayudas de formulario |
| `text-body` | 16 px | cuerpo; **todos los inputs** (iOS hace zoom por debajo de 16) |
| `text-lead` | 17 px | transcripción en desktop |
| `text-glance` | 20 px | **pista** (19 px en pantallas ≤ 480 px: esa regla ya existe hoy en `console.css`) |
| `text-glance-lg` | 24 px | pista en desktop ≥ 1280 px |

`line-height` 1.45 (cuerpo) y 1.5 (pista). Números de tiempo y latencia con `tabular-nums`.
El tamaño de la pista **no** se llama `text-hint` (ya es la utilidad de color ámbar `text-hint`): usar `text-glance`.
`font-mono` para la vista previa del prompt, ids y fragmentos TOML.

## Espaciado, forma y profundidad

- Escala de 4 px de Tailwind. Padding de página 12 px (phone) / 16 px (≥ 640). Hueco entre filas de
  transcripción 8 px.
- Radios: controles `rounded-control` (10 px), tarjetas/hojas `rounded-card` (14 px), pills `rounded-pill`.
- **Sin sombras**: la profundidad es borde + cambio de superficie. (Las sombras se ven mal sobre oscuro y
  cuestan en pantallas de celular de gama baja.) Excepción: la hoja inferior lleva un borde superior y
  `bg-scrim` detrás.
- Altura mínima de cualquier control interactivo: `min-h-target` (44 px). En filas densas (chips de
  estilo) el chip mide 32 px pero su **área táctil** se extiende a 44 con padding transparente.

## Movimiento

- Medidor: `transition: width 90ms linear` (ya existe). Resaltado de salto a nota: 1.4 s (ver 04).
- Todo se desactiva con `prefers-reduced-motion` (regla base en `theme.css`).
- Nada anima al llegar texto de la transcripción o de la pista (cada milisegundo cuenta, y se lee de reojo).

## Iconografía

Pocos iconos, siempre acompañados de texto en acciones primarias. Un solo set de SVG en línea
(`lucide-svelte`/`@lucide/svelte` **o** SVG escritos a mano; decisión del agente, sin fuentes de iconos).
Los iconos decorativos llevan `aria-hidden="true"`; los botones solo-icono, `aria-label`.

## Componentes

Carpeta `web/src/components/ui/`. Cada uno: props tipadas, **todos** sus estados, accesibilidad, y un
`data-testid` configurable. Los componentes de funcionalidad (`features/…`) se componen de estos.

| Componente | Variantes / props | Estados | Accesibilidad y notas |
|---|---|---|---|
| `Button` | `variant`: `primary` (accent-solid) · `hint` (hint-solid) · `secondary` (raised) · `ghost` · `danger` (borde danger) · `danger-solid`; `size`: `md` (44) · `lg` (52, para Hint/Start) · `sm` (36, solo en barras densas) | default, hover (borde), focus-visible, active, disabled (opacidad .4, no clic), `loading` (spinner + `aria-busy`, mantiene ancho) | `<button type="button">` por defecto. Disabled usa `disabled` real |
| `IconButton` | igual que Button, cuadrado 44 | igual | `aria-label` obligatorio |
| `Pill` | `tone`: `neutral` · `ok` · `warn` · `danger` · `live`; `dot` opcional | — | Texto siempre presente. Reemplaza los `.pill` actuales (sesión, lane, rec, latencia, link, modelo, contexto) |
| `LaneIndicator` | `lane`, `up`, `problem`, `level` | up (●), down (○), problem (rojo + `title`) | Lleva `Meter` mini (44×8) si hay fuente |
| `Meter` | `percent`, `zone`, `fault`, `target` | quiet / ok / clip / fault | `role="meter"` con `aria-valuenow` en dBFS; actualización 10 Hz **sin** re-render del resto |
| `Tabs` | `tabs[{id,label,badge}]`, `value` | seleccionada, foco | `role="tablist"`, flechas izq/der, `aria-controls`. Badge con el contador de notas |
| `SegmentedControl` | opciones; `size` | — | `role="radiogroup"`; usado en tema y estilo de pista |
| `Field` | envuelve label + control + ayuda + error + contador | error, disabled | `<label for>`; error enlazado con `aria-describedby`; el contador no se anuncia en cada tecla |
| `TextInput`, `TextArea` | `maxlength`, `autosize` | focus, error, disabled | ≥16 px. `TextArea` con `resize: vertical` |
| `Select` | **nativo** estilizado | disabled | Nativo a propósito: en móvil abre el selector del sistema. Con listas con clave para no recrear opciones bajo un desplegable abierto |
| `Switch` | `checked` | — | `role="switch"`; usado en "same model for questions", "auto hints" |
| `Card` | `tone`: `surface` · `hint` · `note` · `danger` | — | Contenedor con borde y radio; `as="section"` + título |
| `Banner` | `tone`, `action` | — | Para el estado del socket y avisos persistentes. `role="status"` |
| `Toast` / `ErrorStack` | `code`, `detail` | auto-cierre 8 s solo para no-errores | Sustituye `#errors` (últimos 5). Errores del core = `{code}: {detail}` |
| `Sheet` | `side`: `bottom` (phone) / `right` (desktop) | abierta/cerrada | Foco atrapado, `Escape` y *atrás* cierran, `bg-scrim`, devuelve el foco. Respeta `safe-area` |
| `ConfirmDialog` | `title`, `confirmLabel`, `tone`, `armed` (patrón de dos pasos) | — | Para Stop, borrar perfil/sesión, guardar modelo remoto. El patrón "primer clic arma, segundo ejecuta" se conserva para borrar sesión |
| `EmptyState` | icono, título, texto, acción | — | Perfiles vacíos, historial vacío, sin notas |
| `Kbd` | tecla | — | Para `Space` junto a Hint (solo desktop) |
| `Skeleton` | — | — | Mientras llega `profile` o `models` |
| `Player` | `src`, `lanes`, `rate` | reproduciendo, pausado, cargando, sin audio | Controles nativos de teclado (11); botones ≥ 44 px; `aria-label` con el tiempo |
| `ReviewTimeline` | `duration`, `activity`, `markers`, `audioSpan`, `value` | arrastrando, foco | `role="slider"`, `aria-valuetext` "m:ss of m:ss"; marcas con texto alternativo; colores `them`/`you`/`note`/`hint`/`ask` (sin tokens nuevos) |

### Componentes de funcionalidad (definidos en 04–07)

`AppShell` (AppBar + navegación + hojas) · `StatusBar` · `HintCard` · `StyleChips` · `TranscriptView`
(`TranscriptLine`, `NoteRow`, `JumpToLive`) · `NotesPanel` (`NoteItem`, `ExportNotesButton`) · `AskPanel`
(`AskItem`) · `Composer` · `ProfileList` · `ProfileEditor` · `SizeMeter` · `PromptPreview` · `ModelSlotCard` ·
`ConnectForm` · `CheckResults` · `AudioPanel` · `SessionList` · `SessionViewer` · `ReadinessList`.

## Convenciones de Tailwind

- Clases semánticas únicamente; componer con Svelte (`class` props), no con `@apply` (excepto reglas base).
- Prefijo móvil primero: base = phone; `sm:` ≥640; `lg:` ≥1024; `xl:` ≥1280.
- Nada de valores arbitrarios (`w-[437px]`) salvo ancho del lateral (`lg:w-[420px]`, `sm:w-80`).
- `dark:` solo si un componente necesita algo que **no** es color (p. ej. quitar un borde). Evitarlo.
- Ordenar clases con el plugin oficial de Prettier para Tailwind.

## Accesibilidad (mínimos, no negociables)

- Contraste: el de `tokens/contrast-report.md`. No introducir pares nuevos sin añadirlos a `pairs` de
  `tokens.json`.
- Teclado: todo operable; orden de foco = orden visual; foco visible (anillo `accent` 2 px).
- **Pista (F8)**: el contenedor es `aria-live="polite"` con `aria-busy="true"` mientras se escribe y
  `aria-busy="false"` al terminar; no `assertive` y no anunciar cada delta.
- Transcripción: `role="log"` `aria-live="polite"` (como hoy, pero sin releer todo en cada render).
- Estados no solo por color (ver principio 5). `lang` del documento = `en` (UI en inglés); el texto de
  transcripción y pista lleva `lang` del perfil (`es`/`en`) para los lectores de pantalla.
- Zoom 200% y 320 px de ancho sin pérdida de función.
