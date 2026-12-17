# Primeros pasos

Montar Susurro de extremo a extremo: una máquina ejecutando los modelos, otra capturando
audio, y un teléfono o segunda pantalla mostrando las sugerencias.

Lee [Hardware](../hardware.md) primero si no tienes claro que tu máquina pueda con esto.
En corto: Apple Silicon con 16 GB, o un equipo x86 con 8 GB de VRAM. Por debajo de eso, el
modelo de voz y el de lenguaje no se mantienen residentes a la vez.

!!! warning "Medido en una sola máquina"
    Estas instrucciones funcionan. Si funcionan *lo bastante rápido* se ha medido en una
    máquina, el Mac mini de referencia, con los modelos de [Modelos](models.md). En
    cualquier otra, si las sugerencias llegan tarde para servir, eso es lo que hay que
    medir antes de cambiar cualquier otra cosa.

## 1. Pruébalo sin ningún modelo

Haz esto primero, incluso si tienes el hardware. Cuesta dos minutos, demuestra que la
fontanería funciona, y significa que un problema posterior es un problema de modelo y no
un misterio.

Necesitas Python 3.11 o posterior y la biblioteca Opus, a la que se enlaza el decodificador
de audio: `sudo apt-get install libopus0` en Debian o Ubuntu, `brew install opus` en macOS.

```bash
git clone https://github.com/vladimir1284/susurro
cd susurro
python3 -m venv .venv
.venv/bin/pip install -e ".[core]"
.venv/bin/susurro-core
```

Imprime una URL de consola con un token dentro. Ábrela en la misma máquina.

Todavía no hay perfiles, así que **Start** está desactivado. Pulsa **New**, dale una
etiqueta y algo de texto de fondo, y pulsa **Save**. Start ya está disponible.

Pulsa **Start** y luego **Hint**. Aparece texto enlatado. No se transcribió ni se generó
nada: el núcleo trae un reconocedor con guion y un generador enlatado para que la consola,
el protocolo y el cliente de captura se puedan trabajar sin modelos. Eso es el sistema
entero salvo las dos piezas caras.

## 2. Instala los modelos

```bash
.venv/bin/pip install -e ".[core,whisper,openai,vad]"
.venv/bin/pip install --no-deps silero-vad==6.2.3
```

La última línea va aparte a propósito. `silero-vad` declara dependencia de torch, y solo se
usa el fichero ONNX de 2 MB que trae, así que instalar torch por él sería absurdo.

**¿Ya tienes whisper.cpp?** No necesitas `faster-whisper` y no se descarga nada. Arranca
`whisper-server -m <modelo ggml> -l <idioma> --port 8081` donde viva el modelo y apunta el core ahí:

```toml
[stt]
backend = "whispercpp"
base_url = "http://127.0.0.1:8081"
```

El core sigue funcionando si esa máquina está al otro lado de la red; haz un túnel del puerto en vez
de exponerlo, porque `whisper-server` no tiene autenticación.

Después arranca un servidor de modelo de lenguaje. Cualquiera de estos habla la API que
Susurro espera:

```bash
llama-server -m <modelo>.gguf -c 16384 --port 8080 --reasoning off    # llama.cpp
mlx_lm.server --model <repo> --port 8080             # MLX, Apple Silicon
```

Qué modelo, con qué opciones, está en [Modelos](models.md): el montaje medido es
gemma-4-E2B con `llama-server`, y `--reasoning off` no es opcional. Un modelo de 8B
cuantizado a 4 bits es el techo en una máquina de 16 GB; el porqué está en
[Inferencia](../architecture/inference.md#la-restriccion-que-manda-es-la-memoria).

## 3. Configura el núcleo

```bash
cp core.toml.example core.toml
python3 -c "import secrets; print(secrets.token_urlsafe(16))"   # un token
```

Edita `core.toml`: pon el token, pon `[stt] backend` (`"whisper"`, o `"whispercpp"` con su
`base_url`) y `[llm] backend = "openai"`, y comprueba que `[llm] base_url` coincide con el
servidor que arrancaste.

Para abrir la consola en un teléfono, pon en `[server] host` la dirección de esta máquina en
tu LAN (`hostname -I` en Linux, `ipconfig getifaddr en0` en macOS). El valor por defecto,
`127.0.0.1`, solo responde a esta máquina.

Pon `[stt] language` al idioma que vas a hablar de verdad. Una sesión está en un idioma de
principio a fin — ver [Pipeline de audio](../architecture/audio.md#un-solo-idioma-por-sesion).

Deja `[session] record = false` salvo que quieras transcripciones escritas a disco. Está
apagado por defecto a propósito. Aun así puedes grabar una sesión cada vez desde la consola:
el selector junto a **Start** elige off, la transcripción, o la transcripción y su audio.

Después comprueba que todo lo que nombra está ahí, y arráncalo:

```bash
.venv/bin/susurro-core --config core.toml --check
.venv/bin/susurro-core --config core.toml
```

`--check` habla de verdad con cada servidor de modelos e imprime una línea por dependencia;
sale con error si una sesión no funcionaría. [Modelos](models.md#comprobar-antes-de-una-llamada)
muestra cómo se ve una ejecución correcta.

Con `[stt] backend = "whisper"`, la primera ejecución descarga el modelo de voz, lo que tarda unos minutos. Ocurre al pulsar
**Start**, y la consola muestra la sesión como cargando hasta que termina: es normal, no un
cuelgue.

## 4. Captura el audio

### En la consola, cuando el núcleo corre en la máquina de la reunión

En Linux con PulseAudio o PipeWire, el núcleo captura él mismo los dispositivos de esta
máquina; no hay nada más que arrancar. Abre la consola, pulsa **Audio** y:

1. **Tu micrófono.** Elígelo en la primera lista y habla: su barra debe moverse y quedarse
   alrededor de la marca de -12 dBFS mientras hablas. ¿No sabes cuál entrada es cuál? Pulsa
   **Find my microphone** y habla normal durante tres segundos. Aparece el nombre de la
   entrada que subió con tu voz, con **Use it** si no es la seleccionada. Una entrada que
   sube poco, o que solo zumba, no se ofrece.
2. **La llamada.** Elige **Follow the call (auto)**. El carril far captura entonces la
   salida por la que suena tu navegador, y la sigue cuando cambia: unos auriculares
   Bluetooth que se conectan o se caen a mitad de llamada no hacen perder el carril. Pon
   algo a sonar en la pestaña de la reunión: la barra debe moverse.
3. Cierra el panel. La elección de cada carril se recuerda para el próximo arranque del
   núcleo.

Lo que dicen las barras:

- Un carril en **rojo** en la cabecera o en el panel dice por qué: `digital silence` es una
  entrada que entrega ceros exactos (un dispositivo muerto o equivocado: la entrada USB por
  defecto hizo esto durante 45 minutos de una llamada real); `source lost; reopening it` es
  un dispositivo que desapareció y se reintenta hasta que vuelve.
- **All sources** lista todas las entradas y salidas de la máquina, cada una con su barra,
  mientras el panel está abierto. Con el panel cerrado no queda nada abierto salvo las
  fuentes de los dos carriles.
- Los dispositivos se pueden cambiar a mitad de llamada, sin parar la sesión.

### Con el cliente de captura: otra máquina, o una grabación

En la máquina que aloja la reunión, **no** en la que ejecuta los modelos, si puedes
evitarlo. 16 GB alcanzan para los modelos o para una videollamada, no cómodamente para
ambos.

=== "Linux"

    ```bash
    .venv/bin/susurro-capture --list-devices
    .venv/bin/susurro-capture \
      --core ws://<host-del-nucleo>:8723 --token "$SUSURRO_TOKEN" \
      --mic <tu nodo de micrófono> \
      --far <el monitor de tu sink de salida>
    ```

    El carril `far` es el **monitor** del sink por el que reproduce tu aplicación de
    reunión. Ese es el flujo que lleva la voz de los demás.

=== "macOS"

    No soportado: todavía no hay backend de captura para macOS. Ejecuta el cliente de
    captura en una máquina Linux, o usa el modo de repetición de más abajo.

=== "Sin dispositivos de audio"

    ```bash
    .venv/bin/susurro-capture \
      --core ws://localhost:8723 --token "$SUSURRO_TOKEN" \
      --replay-mic yo.wav --replay-far ellos.wav
    ```

    WAV mono de 16 kHz y 16 bits. Útil para pruebas, para máquinas sin hardware de sonido,
    y para reproducir un problema de transcripción contra el mismo audio dos veces.

Los indicadores `mic` y `far` de la consola se ponen verdes según conecta cada carril.

## 5. Abre la consola en otro sitio

`http://<host-del-nucleo>:8723/?token=…` en un teléfono o un segundo monitor.

Que sea otro sitio es justamente el punto. Las sugerencias en la pantalla que compartes las
ve todo el mundo en la llamada.

Elige un perfil, pulsa **Start** y habla. La transcripción aparece en dos carriles. Una
sugerencia empieza a escribirse sola cuando la otra parte deja de hablar, o de inmediato si
pulsas **Espacio**.

## Cada vez, a partir de ahí

Una vez montado, una llamada son cinco pasos, en este orden:

1. Arranca los servidores de modelos, si no están corriendo (los comandos de
   [Modelos](models.md#el-montaje-medido)). Si viven en otra máquina, abre el túnel hacia
   ellos.
2. `.venv/bin/susurro-core --config core.toml --check`. Arregla cualquier `FAIL` antes de
   seguir; este es el momento en que sale barato.
3. `.venv/bin/susurro-core --config core.toml`.
4. Abre la consola con el enlace que imprimió el núcleo (`console: http://…/?token=…`). Si
   el núcleo captura esta máquina, revisa **Audio**: la barra de tu micrófono se mueve al
   hablar y la llamada está en **Follow the call (auto)**. Si no, arranca el cliente de
   captura en la máquina que aloja la reunión.
5. Elige el perfil, pulsa **Start**. Los dos carriles deben estar en verde antes de que
   empiece la llamada.

`Ctrl-C` para el core y el cliente de captura. Los servidores de modelos pueden quedarse
arriba entre llamadas.

## Cuando no funciona

| Síntoma | Causa probable |
|---|---|
| La consola no conecta | Token que no coincide, o el núcleo escuchando en loopback y tú en otra máquina. Se niega a `0.0.0.0` sin `--allow-public-bind`. |
| La cabecera dice `no token in this link` o `token refused` | A la URL de la consola le falta `?token=…`, o lleva uno viejo. Abre el enlace `console:` que imprimió el núcleo al arrancar. |
| `stt_failed` con `Connection refused` | El servidor de voz no está corriendo, o el túnel hacia él está caído. Arráncalo y luego `--check`. |
| Un carril en rojo con `digital silence` | Esa entrada entrega ceros exactos: muerta, silenciada por hardware o el dispositivo equivocado. **Audio** → **Find my microphone**. |
| Un carril en rojo con `source lost` | El dispositivo desapareció (unos auriculares se cayeron). Se reintenta hasta que vuelva; mientras, elige otro, o usa **Follow the call (auto)** para el carril far. |
| No aparece el botón **Audio** | El núcleo no captura esta máquina: no hay servidor compatible con PulseAudio, o `[capture] local = false`. Usa el cliente de captura. |
| Un carril nunca se pone verde | Nada lo captura: elige una fuente en **Audio**, o el cliente de captura murió o está reintentando (ejecútalo en primer plano y lee su registro). |
| La cabecera dice `no model server` | El núcleo arrancó la sesión y el servidor del modelo no respondió. La transcripción funciona; las sugerencias no, hasta que vuelva. |
| La cabecera dice `loading speech model…` | Primera ejecución, descargando pesos. Unos minutos y desaparece. |
| La cabecera de la consola dice `reconnecting…` | El núcleo no es alcanzable. Todos los controles quedan desactivados hasta que vuelva el socket. |
| `lane_busy` | Ya hay algo conectado en ese carril, normalmente un cliente de captura que olvidaste parar. |
| La transcripción está vacía con los carriles arriba | Dispositivo `far` equivocado: estás capturando silencio. En **Audio**, comprueba que la barra far se mueve mientras suena la llamada, o usa **Follow the call (auto)**; con el cliente de captura, `--list-devices` y prueba el otro monitor. |
| La transcripción se atrasa, o el core registra `lane … is Ns behind real time` | El modelo de voz va ahora más lento que el tiempo real. El core ya descarta parciales para mantener los finales al día, así que lo que ves son parciales más escasos, no un retraso que crece. Si persiste, prueba un modelo más pequeño y ejecuta el benchmark. Un servidor de modelo que comparte máquina con algo pesado puede ir varias veces más lento que una hora antes; mira qué más corre ahí. |
| `stt_failed` con `timed out` | Una petición al servidor de voz tardó más de 30 s: estaba saturado o atascado. Mira el log del propio servidor. |
| El carril `mic` transcribe las palabras de la otra parte | Altavoces: el micrófono las oye. Usa auriculares. Si no puedes, espera líneas cortas y confusas en el carril `mic` mientras ella habla, y a veces relleno tipo "gracias por ver el vídeo"; el core descarta transcripciones que no pudieron pronunciarse, pero no estas. |
| Toda sugerencia falla con `finished without any content` | El modelo piensa antes de responder y se le van ahí todos los tokens. Reinicia `llama-server` con `--reasoning off`; `--check` lo dice. |
| Las sugerencias tardan segundos | Casi seguro el prefill. Ver [Inferencia](../architecture/inference.md#la-cache-de-prompt-es-un-requisito-no-una-optimizacion). |
| Las sugerencias salen en el idioma equivocado | El idioma del perfil, no el del núcleo. Una sesión lo toma del perfil. |
| No hay sugerencia cuando la otra parte calla | `[vad] backend = "off"`, o `silero-vad` sin instalar y el respaldo por energía no los oye. |

## Qué no hace esto

Susurro no se oculta de la pantalla compartida, no evade software de supervisión y no
esquiva la detección. La consola corre en un segundo dispositivo porque las sugerencias no
deben estar en tu pantalla compartida: una consecuencia del diseño, no una función de
sigilo.
