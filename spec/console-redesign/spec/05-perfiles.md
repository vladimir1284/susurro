# 05 · Perfiles: manager y editor

Cubre R5. Un perfil es el **contexto estático de la sesión**: se precarga una vez en la caché del prompt al
hacer *Start* y no cambia mientras dure (`core/session/profiles.py`). Son archivos JSON en un directorio
(`{id}.json`), con escritura atómica; **el formato en disco no cambia** (la consola es una comodidad, no un
formato).

## Lo que hay hoy y por qué no basta

Un panel con etiqueta, idioma, modo y tres cajas (`resume`, `role`, `notes`), botones **Edit/New** en el
header junto a *Start*, id generado con la fecha, sin borrar, sin duplicar, sin tamaño, sin ver qué recibe el
modelo, y el **modo** que no se aplica (F1). Detalle en `00-contexto.md` (F1, F3, F10).

## Qué es cada campo (textos de ayuda del editor)

| Campo UI | Clave en disco | Encabezado en el prompt | Ayuda |
|---|---|---|---|
| **Label** | `label` | — | Nombre para el selector. Se puede cambiar cuando quieras |
| **Language** | `language` (`en`/`es`) | — | Idioma que **transcribe el reconocedor** en esta sesión. Si no coincide con lo que se habla, la transcripción sale mal |
| **Default hint style** | `mode` | — | Estilo de las pistas: `conversational`, `technical` (más largas: enfoque y código), `business`. Cada pista puede cambiarlo con los chips |
| **Background** | `context.resume` | `## BACKGROUND` | Quién eres: CV, experiencia, tecnologías |
| **This session** | `context.role` | `## THIS SESSION` | De qué va esta reunión o entrevista: puesto, agenda, interlocutores |
| **Standing notes** | `context.notes` | `## NOTES` | Instrucciones y datos que el modelo debe tener siempre presentes (tono, cosas a evitar) |

Orden y encabezados vienen de `Profile.preamble()`; el orden **es un contrato** (la caché de prefijo se
invalida si cambia). Dos llamadas con el mismo perfil deben producir el mismo texto byte a byte (hay un test).

Ayuda adicional (verificada en el código): los **nombres propios y términos técnicos** de estos textos se
extraen y se pasan al reconocedor como vocabulario (`core/session/vocabulary.py`, `select_vocabulary` en
`start_session`, hasta 40 términos). Mensaje en el editor: "Names and technical terms you write here also
help the speech recognizer spell them right." El agente debe **leer `vocabulary.py`** antes de redactar el
texto final para no prometer de más.

## Pantalla: lista de perfiles (`#/profiles`)

```
┌─────────────────────────────────────────────┐
│ Profiles                          [ + New ]  │
├─────────────────────────────────────────────┤
│ Senior backend — technical screen            │
│ en · technical          ≈ 780 tokens  ▂▁▁▁▁  │  ← SizeMeter
│ [Edit] [Duplicate] [Delete]       in use ●   │  ← "in use" solo si es el de la sesión viva
├─────────────────────────────────────────────┤
│ Reunión de cliente — industrial              │
│ es · business           ≈ 440 tokens  ▁▁▁▁▁  │
│ …                                            │
└─────────────────────────────────────────────┘
```

- Datos de `profiles` (se amplía con `chars`, ver 08). Orden alfabético por etiqueta.
- **New**: abre el editor con un perfil en blanco que **no existe en el core hasta *Save*** (comportamiento
  actual; es la única forma de crear el primero). Ofrecer **plantillas de arranque** (solo estructura y
  `placeholder`s, sin contenido personal; los fixtures de test son sintéticos y no deben reutilizarse como
  plantillas de usuario): *Technical interview*, *Business meeting*, *Casual conversation*.
- **Duplicate**: pide el perfil completo (`profile.request`), abre el editor con `label = "<label> (copy)"` y
  un id nuevo; no existe hasta *Save*. No requiere comando nuevo.
- **Delete**: `ConfirmDialog` de **dos pasos** (como borrar sesión): el primer clic arma ("Delete?"), el
  segundo envía `profile.delete`. Deshabilitado con tooltip si el perfil está **en uso por la sesión viva**
  (el core también lo rechaza). Texto: "This removes the file profiles/<id>.json. It can't be undone."
- Estado vacío: "No profiles yet. A profile tells Susurro who you are and what the call is about." + **New**.
- Nunca se elige un perfil por el usuario (comportamiento 5); el selector de Inicio parte en "Choose a profile…".

## Pantalla: editor (`#/profiles/<id>`)

Phone: pantalla completa con barra superior fija (← Back · título · **Save**). Desktop: dos columnas
(formulario · vista previa del prompt).

```
┌─ Edit profile ─────────────────────────── [Save] ┐
│ Label        [ Senior backend — technical screen ]│
│ File         profiles/senior-backend.json  (read-only) │
│ Language     (en)(es)    Default hint style (talk)(tech)(biz) │
│                                                   │
│ Background                      1,950 / 3,100 chars │  contador por sección
│ ┌───────────────────────────────────────────────┐ │
│ │ …                                             │ │
│ └───────────────────────────────────────────────┘ │
│ This session …    Standing notes …                │
│                                                   │
│ Size of what the model reads first                │
│ ≈ 780 tokens (estimate) · 3,120 chars             │  SizeMeter con umbrales
│ ▂▂▁▁▁▁▁▁▁▁  7 % of the room left for it           │
│ ▸ What the model sees (preview)                   │  PromptPreview, colapsable
│ [Discard changes]                                 │
└───────────────────────────────────────────────────┘
```

### Reglas del formulario

- **Id**: se genera al **crear** a partir de la etiqueta (`slug`: minúsculas, `[a-z0-9-]`, sin tildes), con
  sufijo `-2`, `-3`… si ya existe. **No es editable después** (cambiarlo sería renombrar el archivo; cambiar la
  etiqueta basta). Se muestra como "File" de solo lectura. Debe pasar `_check_id` (sin `/`, `\`, `.`, `..`,
  ni vacío): validar en cliente **y** el core lo vuelve a validar.
- **Validación en línea** (antes de enviar): etiqueta no vacía; **al menos una sección con texto** (el core
  rechaza "context is empty"); idioma y estilo válidos. Los errores del core (`bad_request`, `bad_transition`)
  se muestran junto al botón Save con el texto del core.
- **Save** deshabilitado si no hay cambios. Al guardar: "saving…" → "saved" cuando llega el listado
  `profiles` actualizado (mecanismo actual). El perfil guardado queda **seleccionado** en Inicio (comportamiento
  actual deliberado).
- **Perfil en uso por la sesión viva**: no se puede entrar al editor en modo escritura. Se muestra de solo
  lectura con un `Banner`: "This profile is in use by the live session: its text is already loaded in the
  model. Stop the session to edit it." (El core ya rechaza el guardado, ver `save_profile`.) Otros perfiles sí
  se pueden editar durante una sesión.
- **Cambios sin guardar**: al salir (botón Back, atrás del navegador, cambio de vista) → `ConfirmDialog`
  "Discard changes?". Cerrar la pestaña: `beforeunload` solo si hay cambios.
- Los campos se rellenan **una vez por perfil cargado**; no reescribirlos en eventos posteriores (el cursor no
  debe saltar) — comportamiento 7. Hasta que llega `profile`, campos deshabilitados + `Skeleton`.
- `maxlength`: el core no pone tope a las secciones; **no inventar uno**. El medidor de tamaño es la guía.

### Indicador de tamaño (`SizeMeter`) — R5

Qué mide: la longitud de `preamble()` (secciones recortadas + encabezados), es decir, lo que se precarga.

| Valor | Cómo se obtiene |
|---|---|
| Caracteres | **Exactos** al escribir, calculados en cliente con la misma regla que `Profile.preamble()`: por cada sección no vacía `len("## HEADING\n") + len(texto.strip())`, más 2 caracteres (`"\n\n"`) entre secciones; el valor autoritativo de un perfil guardado viene del core (`chars`) y se usa para validar la fórmula en un test |
| Tokens | **Estimación**: `ceil(chars / 4)`, siempre con "≈" y la palabra *estimate*. Constante `CHARS_PER_TOKEN = 4` en un solo lugar, con comentario "estimate; calibrate with the tokenizer used in bench/ask_eval.py". **No presentar como medido** (regla de CONTRIBUTING) |
| Presupuesto | **Lo calcula el core** y lo envía (`profile_budget_chars`): `context_tokens × 4 − memory_notes_chars − memory_literal_cap_chars`. Con los valores por defecto (16 384 tokens, 20 000 y 16 000 caracteres) son ≈ 29 500 caracteres. `context_tokens` es el valor **declarado** en `core.toml` (el core no consulta el servidor de modelos), por lo que el meter dice "of the context you declared" |
| Umbrales | `neutral` < 50 % del presupuesto · `warn` ≥ 50 % · `danger` ≥ 100 %. **Son constantes iniciales sin medir**, en un único lugar, ajustables |

Mensajes: neutral — "≈ 780 tokens"; `warn` — "Large profile: long calls will have less room for the
conversation and its summaries."; `danger` — "Too large for the declared context (16,384 tokens): the model
server may cut the prompt without saying so." (esto último está documentado en `docs/guides/models.md`).
Si `context_tokens` no llega (core antiguo), mostrar solo caracteres y tokens estimados, sin barra.

### Vista previa (`PromptPreview`)

Muestra el texto exacto que se precarga (`## BACKGROUND …`), en `font-mono`, colapsable, con scroll interno.
Se actualiza al guardar y **con el borrador mientras se escribe**, pidiendo al core `profile.preview` con
*debounce* de 400 ms (así la vista previa **no puede divergir** de `preamble()`; ver 08). Mientras llega, se
muestra la última versión con la etiqueta "updating…". No bloquea la edición ni el guardado.

### Selector de perfil en Inicio

`Select` nativo "Choose a profile…" con `label · language`; debajo `idioma · modo · ≈ tokens`, y **Edit** /
**New**. Bloqueado en vivo (comportamiento 6). `?profile=<id>` lo preselecciona (marcador directo).

## Corrección de F1 (modo)

- *Start* envía `session.config { profile_id, language: profile.language, mode: profile.mode }`.
- El valor inicial de los chips de la pista = `profile.mode`; el botón **Hint** envía `mode` = chip activo.
- `?mode=` solo se usa si **está presente** en la URL (para marcadores); nunca se rellena por defecto.
- Ajustar el test `test_starting_sends_the_profile_s_own_language` y añadir uno equivalente para el **modo**.

## Criterios de aceptación (Perfiles)

- [ ] Crear, editar, duplicar y borrar un perfil desde phone y desktop; el archivo en disco sigue siendo el mismo JSON.
- [ ] El perfil de la sesión viva no se puede editar ni borrar; la UI lo explica antes de que el core lo rechace.
- [ ] Salir con cambios sin guardar pide confirmación; guardar sin cambios está deshabilitado.
- [ ] El medidor muestra caracteres exactos y tokens como estimación (con "≈"); los umbrales salen de constantes únicas.
- [ ] La vista previa coincide **byte a byte** con `Profile.preamble()` (test contra el core).
- [ ] *Start* con un perfil `business` envía `mode: "business"` (F1 corregido) y el chip inicial es `business`.
- [ ] Un id inválido (`../x`) se rechaza en cliente y, si se fuerza, en el core.
- [ ] Con 0 perfiles, la primera pantalla permite crear uno (sin editar URLs).
