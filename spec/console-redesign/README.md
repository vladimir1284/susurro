# Paquete de especificación: rediseño de la consola de Susurro

Para el agente (o persona) que va a **implementar** la nueva consola de
[`vladimir1284/susurro`](https://github.com/vladimir1284/susurro): sistema de diseño, pantallas, cambios del
core, plan y criterios de aceptación. Línea base: commit `a7ec7f80188cfc7c36bd49e5a1020c7a985b1ca2`
(2026-12-10). Todo está escrito a partir de **leer ese código**; lo no ejecutado se dice.

> Este paquete es solo especificación. No contiene la implementación.

## Qué se pide, en una frase

Reemplazar la consola (HTML/JS sin framework, solo oscura, pensada de facto para escritorio) por una consola en
**Svelte + Tailwind**, **clara y oscura**, que funcione bien en **celular** (dispositivo dedicado a Susurro;
la llamada ocurre en otra PC) y en escritorio; con **notas manuales también en un panel aparte** (clic = salta la
transcripción a ese momento; sobreviven a *Stop* para después de la reunión); una **interfaz de perfiles** clara
(duplicar, borrar, tamaño del contexto, vista previa); y **configuración de modelos editable y simple**. Añadido el 2026-12-13: **grabar el audio de la reunión
desde la consola**, una **vista de revisión** de sesiones pasadas con transcripción, notas y audio sobre la misma
línea de tiempo, y el **análisis posterior** (repaso con el modelo) desde la consola (`spec/11`).

## Orden de lectura

| # | Documento | Para qué |
|---|---|---|
| 1 | `spec/00-contexto.md` | Cómo es el sistema y la consola hoy, **18 comportamientos que no se pueden romper**, 12 defectos encontrados (F1–F12) |
| 2 | `spec/01-requisitos-y-decisiones.md` | Requisitos del dueño (R1–R8), **decisiones (D1–D14)** y supuestos a confirmar (A1–A5) |
| 3 | `spec/02-arquitectura-de-informacion.md` | Modos Preparar/En vivo, mapa de pantallas, breakpoints, wireframes |
| 4 | `spec/03-sistema-de-diseno.md` | Tokens, tema claro/oscuro, tipografía, componentes, accesibilidad |
| 5 | `spec/04-consola-en-vivo.md` | Pista, transcripción, **notas + salto**, preguntas, Stop, reconexión |
| 6 | `spec/05-perfiles.md` | Manager y editor de perfiles |
| 7 | `spec/06-modelos.md` | Configuración de modelos, flujo simple, seguridad |
| 8 | `spec/07-audio-historial-y-estructura-comun.md` | Audio, historial y shell común |
| 9 | `spec/08-protocolo-y-cambios-en-el-core.md` | Comandos/eventos nuevos, cambios en `core/`, docs y tests |
| 10 | `spec/09-arquitectura-del-frontend.md` | Stack, estructura, build, estado, **cómo portar las 92 pruebas** |
| 11 | `spec/10-plan-y-aceptacion.md` | Fases/PRs, matriz de verificación, riesgos, definición de terminado |
| 12 | `spec/11-grabacion-y-revision.md` | **Grabar audio desde la consola, revisar sesiones pasadas sobre una línea de tiempo, análisis posterior** (R9–R11, añadido 2026-12-13) |

## Artefactos

| Ruta | Qué es |
|---|---|
| `tokens/tokens.json` | **Fuente de verdad** de color (claro y oscuro) y de los pares de contraste a validar |
| `tokens/theme.css` | Entrada de **Tailwind v4** (`@theme inline`, variante `dark`, tipografía, radios) → `web/src/app.css` |
| `tokens/theme-vars.css` | Variables CSS por tema (generado) |
| `tokens/contrast-report.md` | Informe de contraste WCAG (generado): **0 fallos** |
| `tools/check_contrast.py` | Valida contraste y mapeos y regenera lo generado: `python3 tools/check_contrast.py --write` |
| `preview/index.html` | **Maqueta estática** (abrir en el navegador): móvil y escritorio, claro/oscuro, y el clic-en-nota que salta la transcripción. Para juzgar dirección, no es la implementación |

## Qué se verificó y qué no

- **Verificado**: contraste WCAG de todos los pares de `tokens.json` en claro y oscuro (0 fallos);
  `tokens/theme.css` **compila con Tailwind v4.3.5** y genera las utilidades usadas en la spec
  (`bg-surface-2`, `text-muted`, `text-hint`, `text-glance`, `min-h-target`, `rounded-control`, variante `dark:` por
  `data-theme`); la maqueta `preview/index.html` se abrió en un navegador real en ambos temas, sin errores de consola.
- **Leído, no ejecutado**: todo lo que se dice del código de Susurro (comportamientos, defectos F1–F12). El repo se
  leyó y **no se ejecutó**; F1 y F12 son inferencias por lectura y el agente debe reproducirlas antes de corregirlas.
- **Sin construir**: no hay código de Svelte ni cambios en el core en este paquete. Los valores de umbrales y
  `CHARS_PER_TOKEN` son **estimaciones** rotuladas como tales.

## Reglas del repo que el agente debe respetar (`CONTRIBUTING.md`)

- **No inventar mediciones**: lo no medido se rotula como estimación.
- **Etiquetar el código no ejecutado.**
- **Documentación en inglés y español, o en ninguna** (`page.md` + `page.es.md`).
- El **prompt es append-only**: el perfil y los modelos no cambian durante una sesión.
- Tests: `ruff check .`, `pytest -q` (incluye Playwright), y los de documentación.
- Código y comentarios en **inglés**, como el resto del repo; las cadenas de la UI, en inglés (D13).

## Decisiones que conviene revisar antes de empezar

Todas están en `spec/01-requisitos-y-decisiones.md`. Las de mayor impacto: **D2** (build commiteado en `console/`), **D7** (las notas
sobreviven a *Stop* y se exportan en el cliente), **D8/D9** (overlay de modelos y confirmación para endpoints
remotos), **D15–D18** (grabación por sesión, WAV en el reloj de la sesión, revisión, repaso). A1 está resuelto: la
"etapa final" ya existe en `bench/` (`merge_notes.py`) y se lleva a la consola (11).

## Cambios del 2026-12-13 (revisión del paquete contra el repo)

- A1 resuelto; F13 (formato de exportación incompatible con `merge_notes.py`), F14 (el core no graba audio),
  F15 (no hay revisión de sesiones) añadidos en 00.
- Requisitos nuevos R9–R11 y decisiones D15–D18 (01); documento nuevo `spec/11`.
- Fase 2 partida en 2a (core de notas, pequeño) y 2b (UI); nuevas fases de grabación, revisión y análisis (10).
- Versión de Node fijada en un solo sitio (09).
- `preview/index.html` **no** incluye todavía la pantalla de revisión.
