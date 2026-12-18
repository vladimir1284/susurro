# Modelos

Qué modelo hace cada trabajo, cómo se configura cada uno, y los comandos exactos del montaje
que se ha medido. Léelo antes de elegir un modelo propio: dos de las formas en que un montaje
que funciona se rompe —un modelo que piensa antes de responder y un contexto demasiado
pequeño para la llamada— no producen ningún error en ningún sitio.

## Un modelo por tarea

| Tarea | Sección de `core.toml` | Dónde corre | Montaje medido |
|---|---|---|---|
| Voz a texto, los dos carriles | `[stt]` | en el core (`whisper`) o en un `whisper-server` (`whispercpp`) | whisper.cpp, `ggml-small.bin` |
| Actividad de voz, fin de turno | `[vad]` | en el core | Silero VAD (ONNX de 2 MB, un hilo de CPU) |
| Sugerencias | `[llm]` | un servidor compatible con OpenAI | llama.cpp, gemma-4-E2B-it Q4 |
| Preguntas escritas | `[assistant]`, si no `[llm]` | el mismo servidor salvo que se configure otro | el modelo de sugerencias |
| Notas de una llamada larga (resúmenes) | `[assistant]`, si no `[llm]` | el mismo servidor salvo que se configure otro | el modelo de sugerencias |

"Medido" quiere decir en una máquina, el Mac mini M4 de 16 GB de referencia, y los resultados
están en `bench/results/`. Nada de esta página se ha medido en otro hardware. Otra máquina,
otro modelo u otra cuantización son una medición nueva, no una sustitución.

## El montaje medido

Dos servidores en la máquina de los modelos, el core donde convenga.

```bash
# Voz: whisper.cpp
whisper-server -m models/ggml-small.bin -l es --host 127.0.0.1 --port 8081

# Sugerencias, preguntas y notas: llama.cpp
llama-server -m gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf \
  --gpu-layers 99 --flash-attn on \
  --ctx-size 16384 --cache-type-k q8_0 --cache-type-v q8_0 \
  --parallel 1 --threads 4 --jinja --reasoning off \
  --host 127.0.0.1 --port 8080
```

```toml
[stt]
backend = "whispercpp"
base_url = "http://127.0.0.1:8081"

[vad]
backend = "silero"

[llm]
backend = "openai"
base_url = "http://127.0.0.1:8080"
```

Por qué está cada opción de `llama-server` que importa:

| Opción | Por qué |
|---|---|
| `--reasoning off` | **Obligatoria con cualquier modelo que pueda pensar.** Con el pensamiento activo, todos los tokens van a `reasoning_content`, `content` queda vacío y cada sugerencia "termina" sin texto. Le pasó a 108 sugerencias seguidas antes de que nadie lo notara. `susurro-core --check` lo detecta. |
| `--ctx-size 16384` | La memoria de las preguntas (`memory_*` en `[llm]`) está dimensionada para él. Con 8192, pon `memory_notes_chars = 12000`. Por debajo, las llamadas largas pierden su principio antes. |
| `--parallel 1` | Un slot: el preámbulo precargado al empezar la sesión se queda en la única caché que reutiliza cada petición. Sugerencias, preguntas y resúmenes se turnan; el core nunca lanza un resumen con una sugerencia en curso. |
| `--cache-type-k/v q8_0` | Más o menos la mitad de memoria de caché que el f16 por defecto. |
| `--jinja` | Usa la plantilla de chat que trae el fichero del modelo, así los mensajes de sistema y de usuario le llegan como se entrenó. |
| `--host 127.0.0.1` | Ninguno de los dos servidores tiene autenticación. Llega a ellos por un túnel ssh (abajo), no exponiéndolos en la LAN. |

El `-l` de whisper-server es solo un valor por defecto: el core manda el idioma de cada
sesión en cada petición, tomado del perfil.

**Por qué estos modelos.** gemma-4-E2B y LFM2.5-1.2B cumplieron la puerta de M0 en el Mac de
referencia (tiempo al primer token en caliente 0,13 s y 0,40 s); LFM2 2.6B no
([Hoja de ruta](../roadmap.md#m0-benchmark)). En cuatro llamadas repetidas gemma dio antes el
primer token en tres, con el mismo error de palabras y la misma tasa de cancelación. Es poca
evidencia —la calidad de las sugerencias nunca se puntuó a ciegas—, así que gemma es el valor
por defecto con mediciones detrás, no un ganador demostrado. LFM2.5-1.2B es el respaldo para
una máquina con menos memoria. Para la voz, `small` con el prompt de vocabulario del perfil
se quedó por delante de Parakeet, que se probó y no admite prompt de vocabulario; su salida
en streaming fue peor que redecodificar.

## Los modelos dentro del core en vez de en un servidor

`[stt] backend = "whisper"` ejecuta faster-whisper dentro del core: sin segundo servidor, pero
los pesos se descargan de Hugging Face la primera vez que empieza una sesión, y el core tiene
que correr en la máquina con la potencia. Sin fijar, `model` sigue el idioma de cada perfil:
`small.en` para inglés, `large-v3-turbo` para español (`core/stt/whisper.py`). Ninguno se ha
cronometrado en el Mac de referencia; whisper.cpp es el camino medido. `device` y
`compute_type = "int8"` pasan tal cual a faster-whisper.

## Usar otro modelo

Sirve cualquier servidor que hable `POST /v1/chat/completions` con streaming: llama.cpp,
Ollama, vLLM, LM Studio, `mlx_lm.server`. Antes de fiarte de un modelo, comprueba tres cosas:

1. **Responde sin pensar antes.** Apaga el pensamiento en el servidor, o elige la variante
   sin pensamiento del modelo. `--check` falla si no.
2. **Su contexto es de al menos 16k tokens**, o los tamaños `memory_*` bajan para encajar.
   Algunos servidores arrancan con un valor por defecto mucho menor y recortan el prompt sin
   avisar; fija el contexto explícitamente.
3. **Es lo bastante rápido.** Una sugerencia solo sirve si sus primeras palabras llegan en
   cerca de un segundo. Mide con el benchmark antes de una llamada real:

   ```bash
   .venv/bin/susurro-bench --label <nombre> --audio <30 s de voz>.wav \
     --stt-url http://127.0.0.1:8081      # quítalo para cronometrar faster-whisper en proceso
   .venv/bin/python -m bench.ask_eval --help   # preguntas sobre una llamada larga
   ```

`[llm] model` es el nombre que va en cada petición. llama.cpp lo ignora; Ollama y vLLM
enrutan por él, así que ahí tiene que ser el nombre del modelo. `api_key` se manda como
token bearer si está puesto.

## Un modelo aparte para las preguntas

Las preguntas y los resúmenes no se leen de un vistazo, así que podrían usar un modelo más
grande y más lento que el de las sugerencias. Añade una sección `[assistant]`; parte de
`[llm]` y sobrescribe lo que nombra:

```toml
[assistant]
base_url = "http://127.0.0.1:8082"
model = "local"
```

El core precarga el mismo preámbulo en los dos servidores al empezar una sesión. Lo que
cuesta: un segundo modelo en memoria, que en 16 GB deja poco sitio al primero; y no hay nada
medido de ello. Sin la sección, un solo modelo lo hace todo, que es el montaje del que salen
los números de esta página.

## Modelos en otra máquina

El montaje de referencia ejecuta el core en un portátil Linux y los dos servidores de modelos
en el Mac, escuchando en `127.0.0.1` allí, alcanzados por un túnel ssh:

```bash
ssh -f -N -L 8080:127.0.0.1:8080 -L 8081:127.0.0.1:8081 usuario@maquina-de-modelos
```

Los `base_url` del core siguen siendo `127.0.0.1`. Un Mac que se duerme congela cada
petición durante segundos; mantenlo despierto (`sudo pmset -a sleep 0`, ver
[Hardware](../hardware.md)).

## Modelos guardados desde la consola

La pantalla **Models** de la consola muestra los tres espacios —Speech, Hints, Questions &
summaries— con dónde corre cada uno y si respondió. **Test models** (ahí y en Inicio) lanza
las mismas sondas que `--check`, más abajo. **Connect** o **Edit** en un espacio: dónde corre,
su dirección (atajos con los puertos habituales de llama.cpp, Ollama, LM Studio y vLLM; no se
escanea la red), **Test connection**, **Save**. Las preguntas usan el modelo de sugerencias
salvo que desmarques *Use the same model as hints*. La consola no arranca ni para servidores
de modelos, no descarga modelos ni cambia opciones del servidor como `--reasoning off`: dice
qué corregir en el servidor cuando una prueba falla. **Equivalent core.toml** muestra los
mismos ajustes como texto.

La consola puede cambiar los modelos sin editar este archivo ni reiniciar el núcleo (no
durante una llamada: el perfil ya está cargado en el modelo). Lo que guarda va a
`$XDG_STATE_HOME/susurro/models.json` —`~/.local/state/susurro/models.json` en la mayoría de
sistemas— y sustituye a `core.toml` en los ajustes de modelos, en nada más:

```
línea de comandos  >  models.json (la consola)  >  core.toml  >  valores por defecto
```

`core.toml` nunca se escribe, así que sus comentarios sobreviven. Borrar `models.json`, o
**Reset** en la consola, vuelve a él. En `[server]`, `models_overlay` mueve el archivo
(`false` conserva los cambios de la consola solo hasta reiniciar) y `models_editable =
false` deja los modelos en solo lectura desde la consola. El archivo puede contener una
clave de API, así que solo lo puede leer su dueño, y la clave no se vuelve a mostrar.

!!! warning "Un modelo fuera de tu red recibe la conversación"
    Al servidor del modelo se le envían la transcripción y el perfil. La consola solo puede
    guardar una dirección fuera de las redes de esta máquina (loopback, rangos privados,
    Tailscale) tras una confirmación explícita, y mientras se use una el núcleo lo registra.
    Ver [Protocolo](../architecture/protocol.md#modelos) para cómo se clasifica una dirección.

`--check` también lee `models.json`, así que comprueba lo que el núcleo va a usar de verdad.

## Comprobar antes de una llamada

```bash
.venv/bin/susurro-core --config core.toml --check
```

Cada línea es una dependencia, probada de verdad: una decodificación en el servidor de voz,
una respuesta de cada servidor de modelo de lenguaje, el modelo Silero cargado, `libopus`
cargada, los perfiles leídos.

```
  ok  opus       libopus loads
  ok  token      set
  ok  profiles   2 in profiles: en-technical-backend, es-business-industrial
  ok  speech     whisper.cpp at http://127.0.0.1:8081 decoded 0.5 s in 0.42 s
  ok  voice      silero loads
  ok  hints      http://127.0.0.1:8080 (gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf) answered 'ready' in 0.19 s
  ok  questions  answered by the hint model
  ok  recording  off
```

`FAIL` quiere decir que una sesión no funcionaría tal como está configurada, y el código de
salida es 1. `warn` quiere decir que funcionaría, pero distinto de lo que seguramente se
quería: un backend falso, Silero sin instalar, un bind a loopback al que un teléfono no llega.
