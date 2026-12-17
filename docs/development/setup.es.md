# Puesta en marcha

Para trabajar en el código. Para instalar y ejecutar Susurro, empieza por
[Primeros pasos](../guides/getting-started.md); para qué modelo hace qué, ver
[Modelos](../guides/models.md).

## Estructura del repositorio

```
susurro/
├── core/
│   ├── protocol.py    # mensajes, framing, validación. Sin E/S.
│   ├── audio.py       # decodificación Opus, un decoder por carril
│   ├── vad.py         # actividad de voz por carril; fin de turno en el carril far
│   │                  # session/ también tiene history.py: grabación y exportación
│   ├── server.py      # ambos extremos WebSocket + la consola como ficheros estáticos
│   ├── main.py        # punto de entrada; backends elegidos por configuración
│   ├── check.py       # --check: cada servidor y dependencia configurados, de verdad
│   ├── stt/           # interfaz de reconocedor, fake con guion, faster-whisper
│   ├── llm/           # interfaz de generador, fake enlatado, cliente compatible con OpenAI
│   └── session/       # perfiles, armado del preámbulo, máquina de estados
├── capture/
│   ├── codec.py       # codificación Opus
│   ├── client.py      # un WebSocket por carril
│   ├── main.py
│   └── backends/      # file.py (reproducción), pulse.py, pipewire.py (nunca ejecutado)
├── console/           # interfaz web estática, sin build; state.js es puro
├── web/               # fuente de la consola nueva (Svelte + Tailwind); ver abajo
├── console-next/      # su salida compilada, commiteada
├── tokens/            # tokens de color de la consola nueva y su informe de contraste
├── tools/             # check_contrast.py
├── bench/             # arnés M0: metrics.py, report.py, run.py
│   └── results/       # mediciones versionadas, un fichero por ejecución
├── tests/
│   └── fixtures/profiles/   # sintéticos; los reales van en local/, ignorado por git
├── docs/              # esta documentación (page.md + page.es.md)
├── core.toml.example
└── mkdocs.yml
```

## Herramientas

Python para núcleo y captura. El ecosistema de reconocimiento de voz vive en Python, y
pelearse con eso para ganar unos milisegundos de arranque es un mal canje.

El cliente de captura también se queda en Python en v1. Codificar en Opus dos flujos mono
de 16 kHz es lo bastante barato como para que un N95 ni se entere. Si la medición dice
otra cosa, el cliente son unos cientos de líneas y reescribirlo en Rust es un trabajo
acotado — lo que en sí mismo es una razón para mantener limpia la frontera del protocolo.

La consola es HTML, CSS y JavaScript planos, sin paso de build. Dibuja una lista con
scroll y habla con un WebSocket; un framework añadiría una cadena de herramientas y no
resolvería nada.

## Ejecutar el núcleo

```bash
cd susurro
python3 -m venv .venv
.venv/bin/pip install -e ".[core,whisper,openai]"
cp core.toml.example core.toml   # y edítalo
.venv/bin/susurro-core --config core.toml
```

Imprime la URL de la consola, token incluido, y los perfiles que encontró.

El núcleo se niega a escuchar en `0.0.0.0` sin `--allow-public-bind`. Se autentica con un
token compartido en un parámetro de consulta, que alcanza para una LAN de confianza y no
alcanza para nada más.

### Modelo de seguridad

Un único token compartido, enviado en la cadena de consulta de la URL sobre `ws://` y
`http://` sin cifrar, y pasado a `susurro-capture` por línea de comandos, donde otros
usuarios locales pueden leerlo. Nada va cifrado en tránsito. Es aceptable para la topología
de referencia (dos máquinas en una LAN o una tailnet que controlas) y para nada más: no
expongas el núcleo a una red no confiable ni lo ejecutes en una máquina con usuarios locales
no confiables. Nada sale de tus máquinas, pero en una red compartida el audio y las
sugerencias los puede leer cualquiera que esté en ella.

### Backends

Ambos se seleccionan por configuración y no por importación, que es lo que permite que el
mismo servidor corra contra fakes en una máquina sin modelos y contra los reales donde los
haya.

| Ajuste | Valores | Notas |
|---|---|---|
| `[stt] backend` | `fake`, `whisper`, `whispercpp` | `fake` reproduce un guion y no necesita modelo. `whispercpp` habla con un `whisper-server` de whisper.cpp en `[stt] base_url`, así que el modelo puede correr en otra máquina y no se descarga nada. |
| `[session] record` | `false`, `true` | Apagado por defecto. Encendido, las sesiones se escriben en `[session] directory`. |
| `[session] record_audio` | `false`, `true` | Con `record`, guarda también el audio de los dos carriles, en el reloj de la sesión (unos 230 MB por hora). |
| `[session] record_from_console` | `true`, `false` | La consola puede elegir, por sesión, off / transcript / audio, y bajarlo a mitad de llamada. `false`: decide solo la configuración. |
| `[session] audio_min_free_mb` | `1024` | El audio se detiene solo por debajo de este espacio libre en disco; la transcripción sigue. |
| `[vad] backend` | `silero`, `energy`, `off` | `off` deja las sugerencias manuales. |
| `[llm] backend` | `fake`, `openai` | `openai` es cualquier servidor compatible con OpenAI: `llama.cpp`, Ollama, vLLM, LM Studio. |
| `[assistant]` | ausente, o las claves de `[llm]` | Preguntas escritas y sus notas. Ausente, el modelo de `[llm]` hace las dos cosas. Presente, parte de `[llm]` y sobrescribe lo que fija. |
| `[capture] local` | `true`, `false` | Activo por defecto donde responde PulseAudio: el núcleo captura los dispositivos de esta máquina y la consola los elige. `mic`/`far` nombran una fuente que se abre al arrancar; `far = "auto"` sigue al sink del navegador. |
| `[capture] remember` | `true`, una ruta, `false` | Lo que la consola elige por carril se conserva entre reinicios, por defecto en `~/.local/state/susurro/devices.json`. Un `mic`/`far` en `[capture]` manda sobre eso. |

Instala solo lo que uses: `.[core]` a secas te da los fakes, que bastan para trabajar en la
consola, el protocolo o el cliente de captura.

### Reproducir una llamada grabada

Todos los falsos de aquí son más amables que una llamada. En una llamada hay dos carriles hablando a
la vez, uno filtrándose en el micrófono del otro, un servidor de modelo que se ralentiza por razones
que nadie vigila, y no hay botón de pausa. `bench.replay_call` alimenta dos carriles grabados
(`mic.wav` y `far.wav`, 16 kHz mono) por el enrutado, la detección de voz y el reconocedor reales a
ritmo de tiempo real, e informa de cuánto tardan los finales, el error de palabras frente a un guion y
si los términos clave salieron bien:

```bash
.venv/bin/python -m bench.replay_call grabaciones/llamada1 --start 150 --end 300 \
    --script bench/fixtures/call_script_es.json --profile es-business-industrial
```

`--extra-latency 1.0` añade un segundo a cada petición al modelo, para ver cómo se comporta el flujo con
un servidor lento; `--max-lag 1e9` desactiva la supresión de parciales para comparar. La puntuación
alinea cada frase del guion por separado, así que las palabras dichas fuera de guion no cuestan nada.
Nunca sobrescribe un archivo `--out` existente. El audio de una llamada real es privado: no lo metas en
el repositorio.

## Ejecutar el cliente de captura

```bash
.venv/bin/susurro-capture \
  --core ws://mac-mini.local:8723 \
  --token "$SUSURRO_TOKEN" \
  --mic default \
  --far @DEFAULT_MONITOR@
```

El cliente reconecta cuando se cae un carril: un reinicio del núcleo o un corte de Wi-Fi no
deben terminar una sesión, y nadie mira la terminal de captura durante una reunión, así que
un cliente que sale en silencio parece exactamente uno que funciona. Un carril rechazado o
un token incorrecto **no** se reintentan: eso es un error de configuración, y reintentar
enterraría el mensaje que lo dice. Un dispositivo que termina o falla (unos auriculares
Bluetooth que se caen, el servidor de audio que se reinicia) se reabre con el mismo nombre,
con un aviso en cada intento y una espera creciente; un archivo reproducido que termina sigue
terminando su carril. `--no-reconnect` lo desactiva todo.

Cuando el enlace no da abasto, se descarta la trama encolada más vieja en lugar de bloquear
el hilo de captura. El dispositivo sigue produciendo igual, así que atascarse pierde el
mismo audio de todas formas: en silencio, más tarde y de golpe. El total se registra al
terminar el carril. En Linux, `--backend auto` (el valor por defecto) usa PulseAudio, o su
capa en PipeWire, cuando `pactl` responde, y PipeWire nativo si no; `--backend
pulse|pipewire` fuerza uno. `--far` acepta un nombre de fuente en Linux
(`@DEFAULT_MONITOR@` es el monitor del sink por defecto); `--list-devices` los lista.
No hay backend para macOS.

El monitor de un sink inactivo no produce datos, así que el backend de PulseAudio rellena
un carril silencioso con silencio al ritmo del reloj. Sin eso, el detector nunca ve la
pausa que termina un turno.

Sin dispositivos de audio a mano —un contenedor, una máquina remota, CI— reproduce un par
de ficheros WAV en su lugar. Tienen que ser 16 kHz mono de 16 bits:

```bash
.venv/bin/susurro-capture \
  --core ws://localhost:8723 --token "$SUSURRO_TOKEN" \
  --replay-mic yo.wav --replay-far ellos.wav
```

La reproducción va a tiempo real por defecto, así que el núcleo ve el mismo patrón de
llegada que vería de un dispositivo. `--speed 0` reproduce tan rápido como el núcleo
acepte, que es lo que usan los tests.

## Abrir la consola

`http://mac-mini.local:8723/?token=…` desde el teléfono o la segunda pantalla. El núcleo
sirve la consola desde el mismo puerto que los extremos WebSocket, así que hay una sola
dirección que recordar.

La consola le pregunta al núcleo qué perfiles existen y los ofrece en un selector, así que
el único parámetro que necesitas de verdad es el token. Los demás preseleccionan una
sesión, lo que sirve para un marcador que entre directo a la correcta:

| Parámetro | Significado |
|---|---|
| `token` | Token compartido del núcleo. Obligatorio. |
| `profile` | Identificador de perfil a configurar al pulsar **Start**. |
| `language` | `en` o `es`. Debe coincidir con el perfil. |
| `mode` | `conversational`, `technical` o `business`. |

**Espacio** pide una sugerencia: es la tecla más grande de cualquier teclado y la única que
puedes acertar sin mirar hacia abajo.

Aparece un indicador de **latencia** en cuanto hay sugerencias medidas: la mediana del
tiempo hasta el primer token de las últimas, verde por debajo de un segundo y ámbar por
encima. Ese umbral es la puerta de M2, y mirarlo durante una llamada es la única forma de
saber que una sesión está dentro del presupuesto, en vez de descubrir después que todas las
sugerencias llegaron tarde para leerse.

**History** lista las sesiones grabadas, muestra una transcripción en Markdown y la descarga
o la borra. Borrar cuesta dos clics: no se puede deshacer, y un diálogo pesaría más de lo
que la decisión merece. Una sesión grabada con su audio muestra su tamaño y se abre con un
reproductor. El selector junto a **Start** elige qué graba la siguiente sesión (off,
transcript, audio); durante la llamada muestra qué se está escribiendo y puede bajarlo sin
parar. Mientras una sesión se graba, un indicador rojo en la cabecera lo dice
("● recording" o "● recording audio"): lo único que un usuario no debe tener que ir a
buscar.

### La consola nueva (en curso)

Se está construyendo una consola nueva en `web/` (Svelte 5, Tailwind 4, TypeScript) que
sustituirá a la estática fase por fase. Se compila a `console-next/`, que está
**commiteado**, para que usar Susurro nunca exija Node. Hoy cubre la llamada en vivo (pista,
transcripción, notas, preguntas), Inicio (perfil, nivel de grabación, empezar, las notas de
la última sesión), Perfiles (crear, editar, duplicar, borrar, con el tamaño de lo que el
modelo lee primero), Sesiones (la lista, y una revisión con el audio, una línea de tiempo, la
transcripción que sigue al audio, notas, búsqueda y exportación) y Audio. La consola
anterior sigue siendo la que sirve el núcleo por defecto. Para probar la nueva:

```bash
.venv/bin/susurro-core --config core.toml --console-dir console-next
```

Para modificarla: Node de la versión mayor de `.nvmrc`, luego `cd web && npm ci`, y
`npm run dev` (servidor de desarrollo que reenvía el WebSocket a un núcleo en el puerto 8723;
abre `http://localhost:5173/?token=…`), `npm run check`, `npm test` y `npm run build` para
reescribir `console-next/`. CI falla si el build commiteado difiere de lo que produce la
fuente.

## Contribuir

El proyecto es AGPL-3.0 y público desde el primer commit. Las contribuciones más útiles al
principio son resultados de benchmark en hardware distinto del Mac mini de referencia: el
diseño está construido sobre las cifras de una sola máquina, y saber dónde se rompe en
otras vale más que las funcionalidades.
