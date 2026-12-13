# 06 · Modelos: configuración desde la consola

Cubre R6: **editable** (hoy es rígido) y **simple para otra persona** ("dónde están mis modelos").

## Estado actual (F11)

Los modelos se definen en `core.toml` (`[stt]`, `[llm]`, `[assistant]`, `[vad]`) y en los flags de procesos
**externos** (`llama-server`, `whisper-server`) que el core **no arranca**. El core construye reconocedor,
generador y asistente **una vez** al arrancar (`core/main.py: build_recognizer/build_generator/build_assistant`).
La consola solo ve `state.stt` (`loading`/`ready`) y `state.llm` (`unknown`/`ready`/`unavailable`).
`susurro-core --check` valida todo, pero solo por línea de comandos (`core/check.py`).
Tabla "una tarea, un modelo" de `docs/guides/models.md`:

| Tarea | Sección | Dónde corre |
|---|---|---|
| Voz a texto (ambos carriles) | `[stt]` | en el core (`whisper`) o en un `whisper-server` (`whispercpp`) |
| VAD / fin de turno | `[vad]` | en el core (Silero) — **fuera de alcance de esta pantalla** (ver "Fase 2") |
| Pistas | `[llm]` | servidor compatible con OpenAI |
| Preguntas | `[assistant]`, si no `[llm]` | el mismo servidor salvo que se configure otro |
| Notas/resúmenes de llamadas largas | `[assistant]`, si no `[llm]` | ídem |

## Alcance de la pantalla "Models" (`#/models`)

**Tres espacios**, cada uno una `ModelSlotCard`:

1. **Speech** (`[stt]`)
2. **Hints** (`[llm]`)
3. **Questions & summaries** (`[assistant]`) — con un `Switch` "Use the same model as hints" (por defecto
   **activado** = sin sección `[assistant]`, el arreglo probado: un servidor, una caché, un preámbulo). Al
   desactivarlo aparece el formulario (partiendo de los valores de Hints).

**Lo que la consola NO hace** (decisión): arrancar/parar `llama-server`/`whisper-server`, descargar modelos,
ni editar flags del servidor (`--reasoning off`, `--ctx-size`). Eso vive en esos procesos. La consola
**indica dónde están** y **comprueba que respondan**, y cuando falla explica qué corregir **del lado del
servidor** (ver "Mensajes de error").

## Flujo simple para alguien que no conoce el toml ("Connect")

Cada espacio tiene estado (`Not configured` / `Ready` / `Unavailable` / `Not tested yet`) y un botón
**Connect** o **Edit**. El asistente de conexión (hoja en phone, panel lateral en desktop):

```
Step 1  Where is it running?
        ( ) On this machine / my network   ( ) Built into Susurro   ( ) Demo (no model)
Step 2  Address
        [ http://127.0.0.1:8080 ]      quick fill: (llama.cpp :8080) (Ollama :11434) (LM Studio :1234) (vLLM :8000)
Step 3  [ Test connection ]   → ✓ answered "ready" in 0.19 s · model: gemma-4-E2B-it…
        Model   [ gemma-4-E2B-it-qat… ▾ ]   ← lista de GET /v1/models si el servidor la ofrece
Step 4  [ Save ]
```

- **Speech**:
  - *Network server (whisper.cpp)* → `backend="whispercpp"`, campo `base_url` (por defecto
    `http://127.0.0.1:8081`, el de la guía), **Test** = decodificar 0.5 s de silencio (lo que hace `check_stt`).
  - *Built into Susurro (faster-whisper)* → `backend="whisper"`; `model` (vacío = por idioma: `small.en` /
    `large-v3-turbo`, según `core/stt/whisper.py`), y bajo **Advanced**: `device` (`auto`…), `compute_type`
    (`int8`). Aviso: "Downloads the model on first start" (la guía lo dice) y "must run on the machine that
    has the compute".
  - *Demo* → `backend="fake"` (solo bajo **Advanced**, rotulado "no real transcription").
- **Hints / Questions**: `backend="openai"`; `base_url`, `model` (nombre que se envía; llama.cpp lo ignora,
  Ollama/vLLM enrutan por él → si el servidor lista modelos, mostrar el selector; si no, campo libre),
  `api_key` opcional (campo `password`; **nunca se vuelve a mostrar**, solo "key set ●" + **Replace**/**Remove**),
  y bajo **Advanced**: `temperature` (0–2, por defecto 0.3) y `context_tokens` (declarado, por defecto 16384;
  alimenta el medidor de perfiles). `backend="fake"` solo bajo Advanced ("canned text").
- Los *quick fill* son **atajos de texto**, no descubrimiento: la consola **no escanea la red** (sería
  intrusivo). Los puertos son los habituales de cada servidor; el agente debe **verificarlos** en la
  documentación de cada uno antes de rotularlos.
- **Test connection** reutiliza los mismos chequeos de `core/check.py` (`check_stt`, `check_llm`,
  `served_model`): una decodificación real, una completion real, y detecta el modelo que "piensa" y devuelve
  `content` vacío (el fallo que dejó 108 pistas vacías). El resultado se muestra como una fila `CheckResults`:
  `ok` / `warn` / `FAIL` + el detalle del core (siempre accesible en "Details", texto crudo).

### Mensajes de error (humanos, más el crudo del core)

| Situación | Texto para la persona | Detalle |
|---|---|---|
| Conexión rechazada / timeout | "Nothing answered at <url>. Is the server running, and is the address right?" | mensaje de `check_llm` |
| Modelo que piensa (contenido vacío) | "This model thinks before it answers, so every hint would come back empty. Turn thinking off in the server (for llama.cpp: `--reasoning off`)." | `check_llm` ya lo detecta |
| Sin texto | "The server answered with no text." | idem |
| Servidor sin `/v1/models` | (sin error) el modelo se escribe a mano | — |
| Contexto menor que el declarado | no se puede detectar: el core no lo consulta | nota fija bajo `context_tokens`: "Set the same size you gave the server (`--ctx-size`)." |
| Modelo remoto | ver "Seguridad" | — |

## Estado y comprobación globales

- En **Inicio**, `ReadinessList` muestra una fila por espacio (modelo + host) con su estado, y **Test models**
  ejecuta los tres tests en paralelo. `llm: unknown` se muestra como "Not tested yet", no como error.
- El estado `loading` del reconocedor ("loading speech model…") y `unavailable` del LLM siguen mostrándose
  en vivo como `Pill` (comportamiento 18).
- Bloque **Equivalent core.toml** (solo lectura, copiable): el fragmento TOML equivalente a lo configurado,
  para quien quiera fijarlo en el archivo. Es texto generado por la consola; **no** se escribe en el core.

## Persistencia y precedencia (D8)

```
CLI  >  overlay (~/.local/state/susurro/models.json)  >  core.toml  >  defaults del código
```

- La UI escribe **solo el overlay**; `core.toml` no se toca (perdería sus comentarios, que son documentación).
- Ruta: `$XDG_STATE_HOME/susurro/models.json` (respaldo `~/.local/state/susurro/`), igual que
  `devices.json` (`core/devices.py: default_remember_path`). Se puede relocalizar con
  `[server] models_overlay = "<ruta>" | false` (`false` = no persistir; los cambios valen hasta reiniciar).
- Escritura **atómica** (temporal + `fsync` + `os.replace`, patrón de `ProfileStore.save`) y permisos
  **`0600`** (puede contener `api_key`). Nunca se registra la clave en logs.
- **Reset to core.toml** borra el overlay y reconstruye desde el toml. La UI lo dice: "Back to what core.toml says".
- **Qué se puede aplicar y cuándo**: solo con la sesión **no viva** (`idle`/`configured`). En vivo la pantalla es
  de **solo lectura** con un `Banner`: "Models can't change during a call: the prompt is already loaded in
  the model. Stop the session first." (misma lógica que el selector de perfil; el core también lo rechaza).
  Aplicar = el core reconstruye reconocedor/generador/asistente (08) y pone `llm` en `unknown`.

## Seguridad (D9) — importante

`models.save` permite apuntar `base_url` a cualquier sitio, y **el token es credencial de escritura**.
Un `base_url` externo enviaría el audio transcrito y el texto del perfil fuera de la red, que es justo lo
que el proyecto promete no hacer. Por eso (en el **core**, además de la UI):

1. **Clasificar el host** de cada `base_url` como `local` o `remote`:
   - `local`: `localhost`, `127.0.0.0/8`, `::1`, privadas RFC 1918 (`10/8`, `172.16/12`, `192.168/16`),
     enlace local y CGNAT `100.64.0.0/10` (el rango de Tailscale).
   - Un **nombre de host** (no una IP) se resuelve (en un hilo, con timeout corto) y es `local` solo si
     **todas** sus direcciones caen en esos rangos. Esto cubre `mac-mini.local` o un nombre de tailnet.
   - IP pública, nombre que resuelve fuera de esos rangos, o que no resuelve ⇒ `remote`. Ante duda, `remote`.
   - Nota: la clasificación se hace al guardar y al comprobar; un DNS que cambie después no se reevalúa.
2. Guardar un endpoint `remote` exige **`confirm_remote: true`** en el comando; si no, `bad_request` con
   "remote model endpoint needs explicit confirmation". La UI muestra un `ConfirmDialog` `danger`:
   "This sends your call transcripts and profile text to <host>, outside your network. Continue?"
3. Mientras haya un espacio `remote`, un `Pill` **danger** permanente "remote model: <host>" en la barra
   (en vivo y en Preparar) y una línea en el log del core al aplicarse.
4. `[server] models_editable = true|false` (por defecto `true`, porque el dueño quiere editar). `false` deja la
   pantalla en solo lectura y hace que `models.save`/`models.reset` respondan `bad_request`.
5. `api_key` **nunca** sale del core: los eventos llevan `api_key_set: bool`.

(Recomendación del autor de la especificación; si prefieres `models_editable = false` por defecto, es un
cambio de una línea en la doc y en el valor por defecto.)

## Fase 2 (no entra en la primera entrega)

Editar `[vad]` (`threshold`, `end_windows`, `bleed_ratio`, `speculate_*`) y los `memory_*` / `transcript_budget_chars`
de `[llm]`: hoy son estimaciones sin medir (el propio `core.toml.example` lo dice). Se pueden **mostrar** en
solo lectura bajo "Advanced" con el texto del toml como ayuda; editarlos requiere la misma infraestructura de
overlay, y conviene hacerlo cuando tengan mediciones.

## Criterios de aceptación (Modelos)

- [ ] Con un `core.toml` válido, la pantalla muestra los tres espacios con host y modelo y el estado correcto.
- [ ] **Test connection** da `ok`/`warn`/`FAIL` equivalentes a `susurro-core --check` para esa misma configuración (test contra servidores falsos, como `tests/test_check.py`).
- [ ] Un modelo que "piensa" produce el mensaje humano de `--reasoning off`.
- [ ] Guardar crea/actualiza `models.json` con permisos `0600`; el toml queda intacto; reiniciar el core conserva lo guardado; **Reset** vuelve al toml.
- [ ] Con la sesión viva no se puede guardar (UI en solo lectura y core con `bad_transition`).
- [ ] Guardar un `base_url` no local sin `confirm_remote` falla en el core; con él, aparece el pill "remote model".
- [ ] `api_key` no aparece en ningún evento, log ni respuesta; la UI solo muestra "key set".
- [ ] Alguien sin conocer el toml conecta un `llama-server` local en ≤ 4 pasos (probar con una persona).
