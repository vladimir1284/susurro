# Inferencia

!!! warning "En su mayoría estimaciones"
    Las cifras de esta página se derivan de especificaciones publicadas de hardware y de
    tamaños de modelo. [M0](../roadmap.md#m0-benchmark) ya midió una parte en la máquina de
    referencia (tiempo hasta el primer token, prefill, velocidad de decodificación, velocidad
    del reconocimiento de voz, efecto del prefill del prefijo; ver
    `bench/results/2026-11-17-awake.md`). La memoria con ambos modelos cargados está medida
    (unos 4.2 GB, muy por debajo de la estimación); MLX y las llamadas largas siguen siendo estimaciones. Si una medición contradice algo de aquí, gana
    la medición y esta página se corrige.

## La restricción que manda es la memoria

El núcleo de referencia es un Mac mini M4 con **16 GB de memoria unificada** y unos
**120 GB/s** de ancho de banda de memoria. Ambos modelos tienen que estar residentes a la
vez: descargar y recargar entre un segmento de transcripción y una sugerencia costaría
segundos.

| Componente | Cuantización | Memoria |
|---|---|---|
| macOS y servicios en segundo plano | — | ~3,5 GB |
| Modelo de voz (`whisper-large-v3-turbo`) | q8 | ~1,6 GB |
| Modelo de lenguaje, clase 8B | q4 | ~5 GB |
| Caché KV, contexto de 8k | — | ~1 GB |
| **Total** | | **~11 GB** |

Quedan unos 5 GB de margen, que es la cantidad correcta: macOS se pone incómodo bastante
antes de agotar la memoria literalmente, y el navegador de la consola más el propio
proceso del núcleo necesitan sitio.

Un modelo de 14B a q4 son unos 9 GB, lo que lleva el total a unos 15 GB. Eso no es un
ajuste apretado, es uno roto. **El techo práctico es la clase 8B** — Qwen3-8B o
Llama-3.1-8B.

## Velocidad de decodificación

Generar cada token exige leer el conjunto completo de pesos desde memoria. Con 120 GB/s y
5 GB de pesos, el techo teórico ronda los 24 tokens/s; el rendimiento real en Apple
Silicon suele quedar apreciablemente por debajo del techo de ancho de banda, así que
planifica con 15–20 tokens/s.

Ese ritmo da forma al producto. Una sugerencia de 40 tokens en viñetas aparece en unos dos
o tres segundos de streaming, y resulta usable porque empiezas a leer la primera viñeta
mientras llega el resto. Un ensayo de 400 tokens tarda veinte segundos y es inútil en una
conversación en vivo. **Las sugerencias son cortas por arquitectura, no por preferencia.**

## La caché de prompt es un requisito, no una optimización

La velocidad de decodificación es la mitad cómoda del problema. El prefill es la mitad
peligrosa.

Un prompt de sugerencia contiene las instrucciones de sistema, tu currículum, la
descripción del puesto o la agenda de la reunión, y la transcripción reciente: digamos
2–3k tokens. Procesarlo desde cero en cada petición mete segundos de latencia delante del
primer token, y revienta el presupuesto entero de
[Pipeline de audio](audio.md#presupuesto-de-latencia) antes de que el modelo haya dicho
nada.

La solución es no procesarlo nunca desde cero. El preámbulo de la sesión —prompt de
sistema más todo el contexto estático— se prefillea **una vez** al arrancar la sesión, y
su caché KV se conserva. Cada sugerencia posterior solo prefillea el delta: las líneas
nuevas de transcripción, del orden de 100 tokens.

Esto exige que el prompt sea estrictamente **de solo anexado**. Cualquier cosa que
reescriba tokens anteriores invalida la caché desde ese punto y reintroduce el coste
completo de prefill. En concreto:

- El contexto estático va primero y no cambia a mitad de sesión.
- Lo que envía `prefill` es exactamente el comienzo de lo que envía cada sugerencia: el
  mensaje de sistema depende del idioma de la sesión y de su preámbulo, y de nada más. La
  instrucción del modo va **después** de la transcripción, así que una sugerencia manual en
  otro modo no cambia el prefijo en caché. Un test lo comprueba para cada idioma y modo.
- Las líneas de transcripción se anexan, nunca se editan — por eso solo entra
  `transcript.final` en el contexto, nunca `transcript.partial`.
- El desbordamiento de contexto se maneja abriendo una rama nueva de caché en una frontera
  de segmento, no reescribiendo el historial en su sitio. En concreto: una sugerencia lleva
  una ventana de líneas enteras de la transcripción, de como mucho
  `[llm] transcript_budget_chars` caracteres (12000 por defecto, unos 3k tokens; una cifra
  conservadora aún sin ajustar con M0). La ventana se queda quieta mientras la transcripción
  cabe. Cuando no cabe, salta hacia delante para conservar como la mitad del presupuesto: un
  fallo de caché y luego un largo tramo tranquilo, en lugar de un inicio de prompt que se
  mueve y descarta la caché en cada sugerencia. El preámbulo nunca está en la ventana, así
  que no hay nada que volver a prefillar.

Ambos runtimes candidatos lo soportan:

| Runtime | Mecanismo |
|---|---|
| Servidor `llama.cpp` | Slots con reutilización de caché de prefijo; `--slot-save-path` para persistencia |
| `mlx-lm` | Objetos de caché de prompt explícitos, guardados y restaurados entre llamadas |

Ambos exponen una API HTTP compatible con OpenAI, así que Susurro los alcanza con un solo
cliente (`core/llm/openai_compat.py`) en lugar de dos rutas de código, y cambiar de uno a
otro es un cambio de configuración. El calentamiento es una completion pedida con
`max_tokens=0`: procesa el preámbulo y llena la caché del servidor sin generar nada. Un
servidor que ignore una petición de cero tokens simplemente mueve ese coste a la primera
sugerencia, lo cual es inocuo.

MLX suele prefillear más rápido en Apple Silicon. [M0](../roadmap.md#m0-benchmark) mide
ambos y elige al ganador por evidencia, no por reputación.

## Sin recuperación en v1

El instinto obvio es poner el currículum y las notas detrás de un recuperador. Resístelo.

Todo el corpus estático —currículum, descripción del puesto, agenda de la reunión, notas
personales— son 2–3k tokens. Cabe entero en la ventana de contexto, y una vez está en la
caché de prefijo no cuesta nada por sugerencia. Un recuperador añadiría un modelo de
embeddings a un presupuesto de memoria que no tiene sitio para él, sumaría decenas de
milisegundos a un presupuesto de latencia que no tiene margen, e introduciría un modo de
fallo donde el párrafo relevante es justo el que no se recupera.

La recuperación se gana su sitio cuando el corpus deja de caber: notas acumuladas de
cincuenta reuniones pasadas, por ejemplo. Eso es una funcionalidad futura real y
explícitamente no de v1.

## Dos presets, un modelo

Los mismos pesos sirven a dos estilos de interacción muy distintos, separados por prompt
de sistema y parámetros de muestreo:

| Preset | Forma de salida | Tolerancia a latencia |
|---|---|---|
| **Conversacional** | 3–5 fragmentos, palabras clave, no frases | Dura: menos de 1,5 s o es ruido |
| **Técnico** | Enfoque, luego esbozo de código | Más laxa: estás en una pizarra o un editor |

Una sugerencia conversacional que se lee como un párrafo falla incluso cuando es correcta,
porque no puedes leer un párrafo y mantener el contacto visual a la vez. El prompt tiene
que imponer la brevedad explícitamente; los modelos no la traen por defecto.

## Generación especulativa

El diseño ingenuo espera a que pulses una tecla. Para entonces la otra parte lleva un
segundo callada, y el presupuesto completo de latencia empieza desde cero.

En su lugar, el núcleo arranca la generación cuando el VAD informa de fin de turno en el
carril `far`. Para cuando decides que quieres una sugerencia, los primeros tokens ya
existen. Si la otra parte retoma la palabra, la generación en vuelo se cancela y se
descarta.

El coste es cómputo desperdiciado en generaciones descartadas. En una máquina dedicada eso
es capacidad que nadie más estaba usando, lo que lo deja casi gratis.

## Preguntas y llamadas largas

Además de las sugerencias, la consola acepta preguntas escritas sobre la llamada: «¿qué
presupuesto dijeron?», cuarenta minutos después de que se dijera. Una sugerencia puede
permitirse olvidar —su ventana (arriba) descarta las líneas más antiguas cuando la
transcripción la desborda—, pero una pregunta no, porque el principio de la reunión es
justo de lo que se le va a preguntar.

Una hora de habla son decenas de miles de caracteres, más de lo que cabe en el contexto de
16k (`--ctx-size 16384`) junto al preámbulo. Así que el asistente guarda la llamada en dos partes
(`core/session/memory.py`):

- **Notas**: resúmenes cortos de bloques cerrados de la conversación, de más antiguo a más
  reciente.
- **Literal**: cada línea posterior al último bloque resumido, palabra por palabra.

Cuando la parte literal pasa de `[llm] memory_compact_chars` (8000), sus
`memory_block_chars` más antiguos (4000, líneas enteras, nunca la más reciente) se resumen
en una nota. Cuando las notas pasan de `memory_notes_chars` (20000, unos 4800 tokens medidos con el
tokenizador del modelo de sugerencias), dos notas vecinas se funden en una: la pareja más
antigua del mismo nivel, como los acarreos de un contador binario, así que cada línea pasa
por unas log2(n) fusiones en vez de pasar la nota más antigua por todas. Una pregunta recibe el preámbulo, las notas, la parte literal, las tres
últimas preguntas con sus respuestas y luego la pregunta.

El diseño sigue la regla de solo añadir en lugar de la alternativa obvia de un único resumen
que se reescribe cada vez:

- Una nota se **añade** y no se edita nunca. Entre dos compactaciones, preguntas
  consecutivas comparten el prompt hasta la última línea dicha, y una compactación cuesta un
  fallo de caché desde donde empezaba el bloque resumido: el mismo trato que el salto de la
  ventana de sugerencias. Reescribir un único resumen movería todos los tokens posteriores
  en cada compactación. Fundir notas sí reescribe el prefijo; con los valores por defecto la
  primera fusión llega tras una hora y media de habla, más o menos (estimación, a partir de
  notas medidas de 600 a 1400 caracteres).
- El presupuesto de notas se queda por debajo de lo que admitiría 16k por el prefill. Con la
  caché fría una pregunta procesa todo, y el Mac de referencia va a unos 600 tokens por
  segundo: con notas de 20000 el peor caso normal son ~7500 tokens, unos 12,5 s, dentro del
  plazo de 15 s para el primer token. Con 30000 serían ~17 s. Con la caché caliente
  (`--cache-ram` de llama-server, activo por defecto) el primer token llegó en unos 0,9 s.
  Con un contexto de 8k, pon `memory_notes_chars = 12000`.
- Un resumen recibe su bloque y nada más. Darle la nota anterior «para dar continuidad»
  hizo que el modelo de 2B copiara esa nota en lugar de resumir, y perdiera los datos de un
  bloque entero.
- Los resúmenes se escriben **en segundo plano, nunca al hacer una pregunta**, así que una
  pregunta no espera por ninguno. Solo corren cuando no hay ni sugerencia ni pregunta en
  curso, y cualquier cosa que necesite el modelo los cancela; el bloque se vuelve a cortar
  en el siguiente momento libre. El servidor de referencia corre una sola ranura
  (`--parallel 1`), así que un resumen corriendo junto a una sugerencia la haría esperar.
- Toda petición —prefill, sugerencia, pregunta, resumen— empieza con el mismo mensaje de
  sistema, así que la que corrió la última deja el preámbulo en la caché para la siguiente.
- Un resumen que falla se reintenta cada 30 segundos, y a la consola se le avisa una vez
  (`compact_failed`). Mientras tanto las preguntas ven la parte literal hasta
  `memory_literal_cap_chars` (16000), descartando sus líneas más antiguas y diciéndolo en el
  prompt y en la consola. Una pregunta siempre funciona, aunque sea con menos de la llamada.
- Las notas se escriben en la grabación de la sesión, para poder comprobar después una
  respuesta contra lo que recibió el modelo.

Esto no es recuperación: no se calcula ningún embedding ni se busca nada, y las notas van
siempre enteras en el prompt.

!!! warning "Medido solo sobre texto sintético"
    `bench/results/2026-11-19-ask-eval.md`: en una reunión sintética de 27 minutos en
    español, con gemma-4-E2B en el Mac de referencia, las preguntas con notas encontraron 15
    de 16 datos (dos veces) frente a 9 con la ventana de sugerencias, sin respuestas
    inventadas, y un resumen tardó de 3 a 7 s. **Fundir notas pierde datos**: con una
    presión de compactación que equivale a una llamada de bastante más de una hora, las
    notas que tuvieron que fundirse no lo hicieron mejor que la ventana (10 a 12 de 16); con
    el espacio que da un contexto de 16k conservaron 15 y 16 de 16 (con 0 y 1 fusiones). Así
    que el caso soportado son llamadas de hasta hora y media, más o menos; pasado eso, los
    detalles más antiguos se difuminan. Las notas además confunden quién dijo qué entre las dos personas del carril
    `them`. Sin medir: habla real, una hora real, otros modelos.
