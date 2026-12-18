# Protocolo

El núcleo expone dos extremos WebSocket y sirve la consola como ficheros estáticos. Puerto
por defecto `8723`.

Ambos extremos exigen un token compartido, pasado como `?token=…`. Es protección a nivel
de LAN solamente — ver [Visión general](overview.md#supuestos-de-red).

## Extremo de captura

`ws://core:8723/capture?token=…`

Del cliente al núcleo. Una conexión **por carril**, así que un cliente de captura abre
dos.

### Saludo

El primer mensaje es JSON y establece el carril:

```json
{
  "type": "hello",
  "protocol": 1,
  "session_id": "2026-11-13T14:02:11Z-a4f1",
  "lane": "mic",
  "codec": "opus",
  "sample_rate": 16000,
  "frame_ms": 20,
  "client": "susurro-capture-linux/0.1.0"
}
```

`lane` es `mic` o `far`. El núcleo responde `{"type":"ready","protocol":1}` o envía un
error y cierra.

### Tramas de audio

Todo mensaje posterior es binario:

```
┌────────────────────────┬──────────────────────┐
│  marca de tiempo       │   paquete Opus       │
│  uint64 LE, microseg.  │   (20 ms, variable)  │
└────────────────────────┴──────────────────────┘
       8 bytes                   N bytes
```

El paquete Opus está limitado a 4000 bytes. El habla a 16 kHz mono queda muy por debajo;
el límite existe para que un flujo que se ha estropeado falle de forma ruidosa en lugar de
acabar en un modelo.

La marca de tiempo sale del reloj monótono del cliente en el momento de captura, no del
reloj de pared. El núcleo la usa para ordenar dentro de un carril y para medir jitter; no
asume que los relojes de dos clientes coincidan.

!!! note "Pregunta abierta"
    La alineación de carriles entre máquinas distintas está sin resolver. En la
    configuración de referencia ambos carriles vienen del mismo cliente y por tanto
    comparten reloj, así que esto no bloquea [M1](../roadmap.md#m1-espina-dorsal). Se vuelve real
    si algún día los carriles se originan en máquinas distintas.

## Extremo de consola

`ws://core:8723/console?token=…`

JSON bidireccional. Sin tramas binarias.

### Del núcleo a la consola

```json
{"type":"transcript.partial","lane":"far","text":"cuéntame de una vez en que","t":12.40}
{"type":"transcript.final","lane":"far","text":"Cuéntame de una vez en que discrepaste con un compañero.","t":12.40,"dur":3.10,"seq":41}
{"type":"hint.start","hint_id":"h-93","trigger":"speculative","mode":"conversational"}
{"type":"hint.delta","hint_id":"h-93","text":"- Rollback de migración, Q2\n"}
{"type":"hint.end","hint_id":"h-93","reason":"complete","tokens":38,"ttft_ms":780}
{"type":"hint.end","hint_id":"h-93","reason":"cancelled"}
{"type":"ask.start","ask_id":"q-4","question":"¿Qué presupuesto dijeron?"}
{"type":"ask.delta","ask_id":"q-4","text":"40k para la fase uno, "}
{"type":"ask.end","ask_id":"q-4","reason":"complete","tokens":27,"ttft_ms":1400}
{"type":"context","notes":6,"literal_lines":41,"compacting":false,"omitted":false}
{"type":"note","note_id":"n-3","text":"pedir el fichero de muestra RHI","t":734.2}
{"type":"notes","notes":[{"note_id":"n-3","text":"pedir el fichero de muestra RHI","t":734.2}]}
{"type":"profiles","profiles":[{"id":"backend-role-acme","label":"Acme — backend senior","language":"es","mode":"conversational","chars":3120}],"budget_chars":29536}
{"type":"preamble","chars":3120,"text":"## BACKGROUND\n…"}
{"type":"profile","profile":{"id":"backend-role-acme","label":"Acme — backend senior","language":"es","mode":"conversational","context":{"resume":"…"}}}
{"type":"sessions","recording":false,"record":{"default":"off","from_console":true},"disk":{"used_bytes":174923776,"free_bytes":81234567168},"sessions":[{"session_id":"2026-11-13T14-02-11Z","profile_id":"backend-role-acme","started_at":"2026-11-13T14:02:11+00:00","ended_at":"2026-11-13T14:48:02+00:00","lines":84,"hints":11,"duration_s":2731.4,"audio_bytes":174923776}]}
{"type":"session","session":{"schema":4,"session_id":"2026-11-13T14-02-11Z","profile_id":"backend-role-acme","language":"en","mode":"conversational","started_at":"2026-11-13T14:02:11+00:00","ended_at":"2026-11-13T14:48:02+00:00","lines":[{"lane":"far","text":"Why did you leave?","t":12.4,"dur":2.1,"seq":1}],"hints":[],"questions":[],"notes":[],"user_notes":[{"note_id":"n-3","text":"ask for the RHI sample file","t":734.2}],"audio":{"lanes":["mic","far"],"rate":16000,"t0":0.0,"t1":2731.4,"bytes":174923776}}}
{"type":"export","session_id":"2026-11-13T14-02-11Z","markdown":"# Session …"}
{"type":"state","session":"live","stt":"ready","llm":"ready","lanes":{"mic":"up","far":"up"},"bleed_ratio":2.0,"hints_auto":true,"recording":"audio"}
{"type":"error","code":"lane_busy","detail":"lane 'mic' is already connected"}
```

Un `hint.end` con `reason: "cancelled"` es el desenlace normal de una generación
especulativa que la otra parte interrumpió. La consola descarta la sugerencia parcial en
lugar de mostrarla.

`ttft_ms` es el tiempo medido desde que se pide la sugerencia hasta su primer token, no
desde que la petición llega al modelo: la planificación y el armado del prompt son latencia
que el usuario también espera. Está presente también en una sugerencia cancelada, cuando la
generación llegó tan lejos: una sugerencia abandonada igualmente midió el modelo. Es la
cifra en la que está enunciada [la puerta de M2](../roadmap.md#m2-sugerencia-manual).

Una sugerencia tiene dos fechas límite. Si no llega un primer token en ocho segundos, o si
el conjunto no termina en veinte, acaba con `reason: "error"`. Ambas son generosas frente al
presupuesto de un segundo: existen para cazar un modelo atascado, no para imponer calidad.
Una sugerencia que llega después de eso no va tarde, es ruido, y una consola diciendo
«writing…» el resto de la llamada es peor que una que dice que falló.

### Preguntas

Una pregunta escrita en la consola (`ask.request`) se responde sobre la conversación hasta
ese momento, en un hilo aparte de las sugerencias. El núcleo repite la pregunta en
`ask.start`, para que todas las consolas muestren el mismo hilo; luego transmite la
respuesta en `ask.delta` y la cierra con `ask.end`. Los motivos son los de una sugerencia,
pero una respuesta cancelada se queda en pantalla hasta donde llegó: se pidió a propósito.
Se escribe una respuesta cada vez; una pregunta nueva sustituye a la que está en curso.

El modelo tiene una sola ranura de caché, así que preguntas, sugerencias y resúmenes se
turnan:

- Una pregunta cancela una sugerencia **especulativa** en curso, y no empieza ninguna
  especulativa mientras se escribe una respuesta. Una sugerencia que pidió el usuario no se
  cancela: termina, y la pregunta espera detrás de ella en el servidor del modelo.
- `hint.request` cancela una pregunta en curso. Pulsar la tecla de sugerencia significa que
  la conversación necesita el modelo ya.
- Los resúmenes solo corren cuando no corre nada más, y cualquier otra cosa los cancela.

Una respuesta tiene dos fechas límite, más holgadas que las de una sugerencia: quince
segundos hasta el primer token, sesenta en total. Ninguna está medida; existen para que la
consola nunca se quede diciendo «writing…».

Una pregunta recibe el perfil, luego **notas** que resumen la parte más antigua de la
llamada, luego cada línea posterior palabra por palabra, y luego las tres últimas preguntas
con sus respuestas, para que una pregunta de seguimiento tenga algo que seguir. Las notas se
escriben en segundo plano a medida que crece la llamada, mientras el modelo está libre (ver
[Inferencia](inference.md#preguntas-y-llamadas-largas)). `context` informa de cómo va eso:
cuántas notas hay, cuántas líneas van literales, si se está escribiendo un resumen, y
`omitted: true` cuando resumir se ha retrasado tanto que las líneas más antiguas sin resumir
se están dejando fuera de las preguntas. La consola lo muestra, porque una respuesta sacada
de un resumen es menos fiable que una sacada de las palabras, y quien lee debe saber cuál
está recibiendo.

Una pregunta tiene como máximo 2000 caracteres, y las vacías se rechazan.

### De la consola al núcleo

```json
{"type":"hint.request","mode":"conversational"}
{"type":"hint.cancel","hint_id":"h-93"}
{"type":"ask.request","question":"¿Qué presupuesto dijeron?"}
{"type":"ask.cancel","ask_id":"q-4"}
{"type":"bleed.set","ratio":3}
{"type":"hints.auto","enabled":false}
{"type":"note.add","text":"pedir el fichero de muestra RHI"}
{"type":"notes.clear"}
{"type":"session.config","profile_id":"backend-role-acme","language":"es","mode":"conversational","record":"audio"}
{"type":"session.start"}
{"type":"recording.set","level":"transcript"}
{"type":"session.stop"}
{"type":"profiles.request"}
{"type":"sessions.request"}
{"type":"session.export","session_id":"2026-11-13T14-02-11Z"}
{"type":"session.load","session_id":"2026-11-13T14-02-11Z"}
{"type":"session.delete","session_id":"2026-11-13T14-02-11Z"}
{"type":"session.delete_audio","session_id":"2026-11-13T14-02-11Z"}
{"type":"profile.request","profile_id":"backend-role-acme"}
{"type":"profile.save","profile_id":"backend-role-acme","label":"Acme — backend senior","language":"es","mode":"conversational","context":{"resume":"…","role":"…","notes":"…"}}
{"type":"profile.delete","profile_id":"backend-role-acme"}
{"type":"profile.preview","context":{"resume":"…","role":"…","notes":"…"}}
{"type":"models.request"}
{"type":"models.save","stt":{"backend":"whispercpp","base_url":"http://127.0.0.1:8081"},"llm":{"backend":"openai","base_url":"http://127.0.0.1:8080","model":"local","temperature":0.3,"context_tokens":16384},"assistant":null,"confirm_remote":false}
{"type":"models.reset"}
{"type":"models.check","draft":{"llm":{"backend":"openai","base_url":"http://192.168.1.20:11434","model":"qwen3.5:9b"}}}
```

## Dispositivos de audio

Cuando el núcleo corre en la máquina que tiene el micrófono y la reunión, puede capturar él
mismo los dos carriles (`core.devices`, activo por defecto donde responde un servidor
compatible con PulseAudio; `[capture] local = false` lo apaga). La consola elige entonces
la fuente de cada carril, ve el nivel en vivo de cada fuente y cambia de dispositivo a mitad
de llamada sin detener la sesión. `susurro-capture` sigue siendo la vía para un replay, o
para un carril capturado en otra máquina; un carril que ocupa aparece aquí como `busy` y se
toma cuando se desconecta.

```json
{"type":"devices.open"}
{"type":"devices.close"}
{"type":"devices.select","lane":"mic","source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo"}
{"type":"devices.select","lane":"far","source":"auto"}
{"type":"devices.probe","lane":"mic"}
{"type":"devices","sources":[{"name":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","label":"fifine Microphone","kind":"input","default":false,"apps":[]},{"name":"bluez_sink.41_42.a2dp_sink.monitor","label":"Monitor of headset","kind":"monitor","default":false,"apps":["chrome"]}],"lanes":{"mic":{"selected":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","status":"ok"},"far":{"selected":"auto","source":"bluez_sink.41_42.a2dp_sink.monitor","status":"ok"}},"recommended":{"mic":{"source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","reason":"loudest_input"},"far":{"source":"bluez_sink.41_42.a2dp_sink.monitor","reason":"call_app"}},"probe":{"state":"heard","source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo"}}
{"type":"levels","levels":{"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo":{"peak":-18.2,"rms":-37.5,"fault":null}}}
```

`devices.open` mide todas las fuentes hasta `devices.close` o hasta que la consola se
desconecta; sin él solo están abiertas las fuentes que usa un carril, así que un núcleo en
reposo no tiene abiertos todos los micrófonos de la máquina. `devices` se envía al
conectar, con `devices.open` y cada vez que cambia una selección, la salud de una fuente o
la lista de dispositivos. `levels` llega diez veces por segundo mientras se mide algo: pico
y RMS en dBFS desde el anterior, con suelo en `-90`.

`devices.select` acepta un nombre de fuente, `null` para dejar de capturar ese carril aquí,
o `"auto"` solo para el carril far: el monitor del sink por el que suena un navegador o una
aplicación de llamadas, seguido cuando cambia (unos auriculares Bluetooth que se conectan o
se caen). El `status` de un carril es `ok`, `retrying` (su fuente terminó o falló y se está
reabriendo, con espera creciente: un carril nunca muere en silencio), `busy` (lo ocupa un
cliente de captura) u `off`.

`fault` señala lo que se vio en dispositivos reales: `zeros` es una entrada que lleva dos
segundos entregando silencio digital exacto (un micrófono real siempre tiene ruido de
fondo; los monitores quedan exentos, un sink en reposo está en silencio), `dc` un
desplazamiento medio por encima del 5 % del fondo de escala.

`recommended.*.reason` dice cuánto fiarse de la sugerencia: `call_app` (el sink por el que
suena una llamada), `default_sink`, `speech` (una prueba de habla oyó al usuario en esa
entrada), `default_source` (la entrada por defecto del sistema, medida y sana),
`loudest_input` (la de por defecto falla o no está), `unmeasured` (una suposición: abre el
panel para medir), `none`.

Entre dos micrófonos que funcionan, solo la voz del usuario dice en cuál habla.
`devices.probe` (solo carril mic) mide todas las entradas durante tres segundos mientras el
usuario habla. La entrada ganadora tiene que subir al menos 10 dB sobre su propio momento más
bajo, contando el nivel justo antes de la prueba, y llegar a -50 dBFS; entre las que lo
cumplen gana la más alta, porque el micrófono integrado de un portátil también oye al
usuario, desde más lejos. `probe` en `devices` es `null` antes de ninguna prueba, luego
`{"state":"listening","seconds":3}`, y después `{"state":"heard","source":…}` o
`{"state":"silent"}`. La prueba recomienda; nunca selecciona. Una entrada oída sigue
recomendada mientras esté presente y sana.

Lo que la consola selecciona se conserva entre reinicios del núcleo, por defecto en
`~/.local/state/susurro/devices.json` (`[capture] remember`: una ruta, o `false`). Un `mic` o
`far` escrito en `[capture]` manda sobre eso.

## Sesiones grabadas

**Apagado por defecto.** El argumento de este proyecto es que una conversación se queda en
máquinas que son tuyas; escribir cada reunión a disco sin pedirlo lo socavaría. Una sesión
graba uno de tres niveles: `off`, `transcript` o `audio` (la transcripción y el audio de los
dos carriles). La configuración pone el valor por defecto (`[session] record`,
`record_audio`); `session.config` puede elegir otro para la siguiente sesión con `record`,
salvo que `[session] record_from_console = false`, y entonces se rechaza (`bad_request`). La
elección dura una sesión. `state` dice en `recording` qué está escribiendo la sesión en vivo
ahora mismo, para que la consola pueda decir cuándo está ocurriendo: una herramienta que
graba conversaciones en silencio no es una en la que nadie deba confiar. `sessions` dice el
nivel por defecto, si la consola puede elegir (`record`) y el espacio en disco que ocupan
las grabaciones y el que queda (`disk`); su indicador `recording` dice si la configuración
graba por defecto.

`recording.set` cambia el nivel de la sesión en vivo sin pararla. Bajarlo siempre se
permite: si la otra parte pide no ser grabada, tiene que poder cumplirse a mitad de la
llamada, y parar la sesión costaría la caché del prompt. Subir desde `off` empieza una
grabación que ya contiene las líneas dichas hasta ese momento; el audio empieza en ese
instante. El audio corre como mucho una vez por sesión, así que volver a encenderlo después
de apagarlo se rechaza (`bad_request`). Fuera de una sesión en vivo, `recording.set` es un
`bad_transition`.

Una sesión grabada es un fichero JSON con el perfil que usó, cuándo corrió, la transcripción
confirmada, las sugerencias con sus métricas, las preguntas con sus respuestas y las notas en
que el asistente resumió la llamada, para poder comprobar después una respuesta contra lo
que el modelo recibió de verdad. `session.load` responde con el fichero entero como un evento `session`, que es lo que lee la
pantalla de revisión de la consola: todos sus tiempos (`t`, `at`) están en el reloj de la sesión,
que es también el del audio, así que una línea en `t = 734.2` está en el segundo 734,2 del audio.
`session.export` renderiza Markdown a partir
de él bajo demanda en lugar de guardar una segunda copia, y `session.delete` lo borra:
borrar tiene que ser tan fácil como grabar. Una sesión vacía no se escribe, así que un
arranque accidental no entierra las que importan.

El fichero se escribe mientras transcurre la llamada, no solo al pararla: tras cada línea
final y cada sugerencia terminada el núcleo lo reescribe de forma atómica, así que una
caída, un Ctrl-C o un corte de luz dejan todo hasta la última de ellas. Una sesión
interrumpida no tiene `ended_at`. No se escribe nada si la grabación no está activada.

Una sugerencia cancelada también se graba. Después resulta útil ver qué estaba a punto de
decir y si abandonarla fue lo correcto.

### Audio

Con `audio`, los dos carriles se escriben junto al fichero JSON, en
`<session_id>.audio/mic.wav` y `far.wav`: 16 kHz, mono, 16 bits, el formato que usa
`recordings/<call>/`, así que las herramientas de `bench/` los leen igual que una llamada
grabada. Cada trama se escribe en su lugar del reloj de la sesión, el mismo reloj del `t` de
cada línea, así que un segundo dentro del fichero es un segundo dentro de la sesión desde
donde empezó el audio: el `audio.t0` de la grabación (0 salvo que el audio se encendiera a
mitad de llamada; `audio.t1` es donde terminó). Los huecos de más de 0,1 s, como un cliente
de captura que se reconecta, se guardan como silencio; el jitter de llegada más corto no se
rellena, así que el fichero puede ir hasta esa cantidad por detrás del reloj. El carril mic
se escribe tal como llegó, antes del filtro de altavoces. Son unos 230 MB por hora de
llamada (aritmética, no una medición).

Cuando el disco tiene menos espacio libre que `[session] audio_min_free_mb` (1024 por
defecto), el audio se detiene solo, un `error` con código `history_failed` lo dice y la
transcripción sigue. Una sesión en la que nadie habló tampoco guarda audio.
`session.delete` borra una sesión con su audio; `session.delete_audio` borra solo el audio.
Ninguno de los dos se permite sobre la sesión que se está grabando (`bad_transition`).

El audio de una sesión grabada se sirve por HTTP en el mismo puerto:

```
GET /sessions/<session_id>/audio.wav?token=…
```

La respuesta es un único WAV estéreo compuesto al pedirlo a partir de los dos ficheros,
canal izquierdo el carril mic, canal derecho el carril far (un carril más corto o ausente es
silencio), así que un navegador reproduce y salta por una sesión con un solo elemento
`<audio>`. El token se exige igual que en los endpoints WebSocket (`401` sin él). Cada
respuesta es un `206 Partial Content` de como mucho 1 MiB, según el `Range` de la petición
(`bytes=0-` si no trae ninguno); los navegadores piden el resto por su cuenta. Un rango
imposible de servir es un `416`. No se sirve nada más de `[session] directory`.

## Perfiles

`profiles` lleva solo etiquetas; `profile.request` trae uno completo, contexto incluido,
para el editor. `profile.save` lo escribe, creando el perfil si el identificador es nuevo,
y el núcleo responde con un listado fresco: primero a la consola que guardó y luego a todas
las demás, porque dos pantallas es una configuración normal y un selector obsoleto es una
trampa.

`profile.delete` borra el fichero del perfil y se responde como un guardado, con un listado
fresco a todas las consolas. No hay deshacer; la consola pregunta dos veces. Borrar un perfil
que no existe es un `bad_request`.

Cada entrada de `profiles` lleva `chars`, la longitud del preámbulo de ese perfil: el texto
que se precarga en el modelo antes de la conversación. `budget_chars` es cuánto puede medir
un perfil antes de que las llamadas largas empiecen a perder sitio: `[llm] context_tokens` × 4
caracteres, menos la memoria de las preguntas (`memory_notes_chars` y
`memory_literal_cap_chars`). Es **una estimación**: cuatro caracteres por token es una regla
práctica, y el núcleo toma `context_tokens` de la configuración en vez de preguntárselo al
servidor del modelo. No aparece si `context_tokens` no está definido (0), y vale `0` si la
memoria de las preguntas por sí sola es mayor que el contexto.

`profile.preview` recibe un `context` borrador y responde a la consola que lo pidió con
`preamble`: el texto exacto que el perfil precargaría, construido por el mismo código que una
sesión real y sin escribir nada. Un borrador vacío se previsualiza como cadena vacía.

Un guardado o un borrado se rechaza para el perfil con el que se construyó una sesión **en vivo**. Su
contexto ya está prefilleado en la caché del modelo, así que sobrescribirlo dejaría a la
consola mostrando texto que el modelo nunca ha visto, sin nada que lo indique. Los demás
perfiles se pueden editar a mitad de sesión.

!!! warning "Esto convierte el token en credencial de escritura"
    `profile.save` escribe ficheros en la máquina del núcleo. Quien alcance el puerto y
    tenga el token puede crear y sobrescribir perfiles. Los identificadores de perfil se
    rechazan si pudieran direccionar algo fuera del directorio de perfiles —comprobado aquí
    y en el almacén de perfiles— pero eso es contención, no autenticación. Ver
    [Visión general](overview.md#supuestos-de-red).

`bleed_ratio` es la regla de altavoces del carril `mic` tal como está ahora
([Audio](audio.md#altavoces)); `0` significa apagada. `bleed.set` la cambia, de `0` a `8`, en
cualquier momento, también con la sesión en marcha, y todas las consolas reciben el nuevo
`state`. No se guarda.

`hints_auto` dice si una sugerencia empieza sola cuando la otra parte deja de hablar.
`hints.auto` la apaga y la enciende en cualquier momento, también con la sesión en marcha;
todas las consolas reciben el nuevo `state`, y no se guarda. Apagarla también cancela una
sugerencia especulativa en curso. La tecla de sugerencia (`hint.request`) y las preguntas
funcionan igual, porque se piden a propósito.

`note.add` guarda una nota que el usuario escribió, solo con una sesión en marcha (fuera de
ella se rechaza con `bad_transition`). El núcleo le pone `t`, segundos desde `session.start`:
el mismo reloj de las líneas de transcripción, así que la nota queda entre las líneas junto a
las que se escribió. Todas las consolas la reciben como `note`. Una nota tiene como máximo
2000 caracteres, y las vacías se rechazan. Una grabación guarda las notas en `user_notes`; la
exportación muestra cada una donde se escribió y las vuelve a listar todas al final.

Las notas sobreviven a *Stop*. El núcleo las conserva hasta el siguiente `session.start` o
`notes.clear`, se haya grabado la sesión o no, para poder leerlas y exportarlas después. Con
la grabación apagada viven **solo en la memoria del núcleo**: reiniciarlo las pierde. Una
consola que se conecta sin sesión en marcha recibe las notas conservadas, si hay, en un único
evento `notes` con la lista completa (si no hay ninguna, no recibe nada). `notes.clear` las
olvida y se responde con un `notes` vacío a todas las consolas; con una sesión en marcha se
rechaza con `bad_transition`, porque las notas son de esa sesión.

`state` informa de lo que están haciendo realmente los dos modelos. `stt` es `loading`
mientras se leen los pesos —la primera ejecución los descarga, lo que tarda minutos— y
`ready` después. `llm` es `unknown` hasta que algo ha hablado con el servidor del modelo, y
luego `ready` o `unavailable` según haya respondido. Ambos decían `ready` sin condiciones
hasta que se arrancó una sesión contra un servidor que no estaba corriendo.

A una consola se la saluda con `profiles` antes que con `state`, para que pueda ofrecer una
elección en lugar de exigir que el identificador se sepa de antemano. `profiles.request`
vuelve a pedir el listado. Un perfil cuyo fichero no se puede leer se deja fuera y se
registra: un fichero malo no debe dejar la consola con un selector vacío.

A una consola que se conecta mientras hay una sesión en vivo se le envía además esa sesión
hasta ahora: cada `transcript.final` en orden y, si se está escribiendo una sugerencia, su
`hint.start` y un único `hint.delta` con el texto escrito hasta el momento, luego cada
pregunta de la sesión con su respuesta hasta ahora, cada nota, y un informe `context`. Un teléfono
cuya pantalla se bloqueó a mitad de la llamada vuelve con la conversación en lugar de una
página en blanco. Los parciales no se reenvían. Un evento emitido justo entre la conexión y
la repetición puede llegar dos veces.

`session.config` debe llegar antes de `session.start`, porque determina el preámbulo
estático que se prefillea en la
[caché de prompt](inference.md#la-cache-de-prompt-es-un-requisito-no-una-optimizacion).
Cambiarlo a mitad de sesión invalida esa caché y por tanto se rechaza, no se acepta en
silencio.

## Modelos

La consola puede ver qué modelos usa el núcleo y, salvo con `[server] models_editable =
false`, apuntarlo a otros sin editar `core.toml` ni reiniciar.

```json
{"type":"models","editable":true,"overlay":"active","context_tokens":16384,"profile_budget_chars":29536,"stt":{"backend":"whispercpp","base_url":"http://127.0.0.1:8081","locality":"local","source":"toml"},"llm":{"backend":"openai","base_url":"http://127.0.0.1:8080","model":"local","temperature":0.3,"context_tokens":16384,"api_key_set":false,"locality":"local","source":"overlay"},"assistant":null}
{"type":"models.checked","results":[{"slot":"llm","status":"ok","name":"hints","detail":"http://127.0.0.1:8080 (gemma-4-E2B) answered 'ready' in 0.19 s","locality":"local"}]}
```

Una consola recibe `models` al conectar, entre `profiles` y `state`, y `models.request` lo
vuelve a pedir. Tres espacios: `stt` (voz), `llm` (sugerencias) y `assistant` (preguntas y los
resúmenes de una llamada larga). `assistant: null` significa que el modelo de sugerencias hace
las dos cosas: un servidor, una caché, un preámbulo precargado, el arreglo que se ha medido.
`source` dice de dónde salen los valores de un espacio (`default`, `toml` u `overlay`), y
`locality` si su servidor está en las redes de esta máquina (`local`) o no (`remote`). Una
clave de API nunca se envía; `api_key_set` dice si hay una.

`models.save` envía los tres espacios. Cada uno se comprueba campo a campo: `backend` es
`fake|whisper|whispercpp` para `stt` y `fake|openai` para los otros; `base_url` debe ser
`http(s)://host[:puerto]`, sin ruta ni credenciales; `model` no puede estar vacío;
`temperature` va de 0 a 2; `context_tokens` (solo el modelo de sugerencias) es el contexto con
el que se arrancó ese servidor, y dimensiona `profile_budget_chars`. `language` no se acepta:
lo fija cada perfil. Una `api_key` omitida conserva la que haya, `""` la quita.

Guardar se rechaza con una sesión en marcha (`bad_transition`): el perfil ya está precargado
en el modelo. Si no, el núcleo construye los backends nuevos, escribe el overlay y solo
entonces los sustituye, así que un fallo (`models_failed`) deja funcionando los modelos
anteriores. `llm` en `state` vuelve a `unknown`, y todas las consolas reciben `models`,
`profiles` (el presupuesto puede haber cambiado) y `state`. `models.reset` olvida el overlay y
vuelve a `core.toml`.

Lo que guarda la consola va a un overlay, `$XDG_STATE_HOME/susurro/models.json` por defecto
(`[server] models_overlay` lo mueve, o `false` conserva los cambios solo hasta reiniciar),
escrito de forma atómica y legible solo por su dueño, porque puede contener una clave de API.
Gana sobre `core.toml` en los ajustes de modelos y en nada más; `core.toml` nunca se escribe.
`overlay` en `models` es `none`, `active` u `off`.

!!! warning "Un endpoint remoto recibe la conversación"
    Las sugerencias y las preguntas envían la transcripción y el perfil al servidor del
    modelo. Un endpoint es `local` si su host es loopback, un rango privado (RFC 1918, enlace
    local, IPv6 único local) o `100.64.0.0/10` (Tailscale), o un nombre cuyas direcciones lo
    son todas; una dirección pública, o un nombre que resuelve fuera o no resuelve, es
    `remote`. Guardar un endpoint remoto sin `confirm_remote: true` se rechaza con
    `bad_request`, en el núcleo y no solo en la consola, porque basta el token para enviar el
    comando. Los nombres se resuelven al guardar y al probar, no después.

`models.check` prueba los modelos en segundo plano, o un `draft` de cualquiera de los
espacios, con las mismas sondas que `susurro-core --check`: una decodificación real de medio
segundo de silencio y una respuesta real a "Reply with the single word: ready". No se envía
texto del usuario, así que un borrador no necesita confirmación. La respuesta,
`models.checked`, va a la consola que preguntó, con `ok`, `warn` o `fail` y el detalle del
núcleo por espacio. Una sonda puede esperar hasta un minuto a un modelo en frío; mientras
tanto se responden los demás comandos. Corre una comprobación a la vez (otra es
`bad_request`), y se descarta si la consola que la pidió se va.

## Códigos de error

Todo error que envía el núcleo lleva uno de estos. La lista es exhaustiva y la comprueba un
test: un código en el código fuente que falte aquí, o uno aquí que nadie emita, rompe la
suite.

| Código | Significa |
|---|---|
| `unsupported_version` | El cliente habla una versión del protocolo que este núcleo no. Se comprueba antes que nada del mensaje, para que a un cliente más nuevo se le diga lo útil. |
| `malformed_message` | Un mensaje JSON no se pudo interpretar, tenía forma incorrecta o traía un campo desconocido. |
| `malformed_frame` | Una trama binaria era demasiado corta, tenía marca de tiempo fuera de rango, o carga vacía o excesiva. |
| `decode_failed` | Un paquete Opus no se pudo decodificar. Un paquete malo se reporta y se omite; el carril sigue en pie. |
| `lane_busy` | Ya hay algo conectado en ese carril. |
| `device_error` | Un comando de dispositivos llegó a un núcleo que no captura dispositivos, nombró una fuente que no existe o pidió `auto` para el carril mic. |
| `bad_transition` | Llegó un comando en una fase de sesión que no lo permite: una sugerencia sin sesión en vivo, `session.config` estando en vivo. |
| `bad_request` | Un perfil falta, es inválido, o no concuerda con el `session.config` que lo nombró; o un cambio de modelos no está permitido (no editable aquí, un endpoint remoto sin confirmación, una comprobación ya en curso). |
| `llm_unavailable` | El servidor del modelo no respondió al arrancar la sesión. La transcripción sigue funcionando; las sugerencias no, hasta que vuelva. |
| `stt_failed` | Una pasada de reconocimiento lanzó una excepción, o el motor de voz no arrancó en `session.start` (la sesión sigue en `configured`). Si fue una pasada, el carril sigue en pie: un tropiezo de transcripción no debe convertirse en un micrófono muerto el resto de la llamada. |
| `history_failed` | La grabación está desactivada, o una sesión grabada falta o no se puede leer. |
| `hint_failed` | La generación lanzó una excepción. El `hint.end` correspondiente lleva `reason: "error"`. |
| `ask_failed` | Responder una pregunta lanzó una excepción, superó una fecha límite o no produjo nada. El `ask.end` correspondiente lleva `reason: "error"`. |
| `ask_unavailable` | El backend de modelo configurado no puede responder preguntas. Los dos que se distribuyen sí pueden. |
| `compact_failed` | Falló el resumen de la parte anterior de la conversación. Se envía una vez hasta que un resumen salga bien; mientras tanto se reintenta cada 30 segundos. Las preguntas siguen funcionando, con menos de la llamada. |
| `models_failed` | Los ajustes de modelos nuevos no se pudieron construir, o el overlay no se pudo escribir o borrar. Se siguen usando los modelos anteriores. |
| `protocol_error` | Código base; no se emite directamente. |

## Perfiles

Un perfil es el contexto estático de una sesión, almacenado en el núcleo:

```json
{
  "id": "backend-role-acme",
  "label": "Acme — backend senior",
  "language": "es",
  "mode": "conversational",
  "context": {
    "resume": "…",
    "role": "…",
    "notes": "…"
  }
}
```

`language` es `en` o `es`, y es toda la configuración de idioma que hay: una sesión está en
un idioma de principio a fin. El núcleo lo usa para seleccionar el reconocedor en
`session.start` —ver [Un solo idioma por sesión](audio.md#un-solo-idioma-por-sesion)— y
para elegir el prompt de sistema en el que se escriben las sugerencias. No hay detección
automática ni cambio a mitad de sesión; cambiar de idioma significa parar y arrancar una
sesión nueva.

`mode` es `conversational`, `technical` o `business`, y fija la forma de las sugerencias,
no su contenido.

Los perfiles son ficheros planos en disco. No hay base de datos, porque no hay problema de
escala que resolver: un usuario tiene un puñado de perfiles, no miles.
