# Spike: capturar el audio de la llamada en macOS

Objetivo: saber si un *process tap* de Core Audio sirve como carril `far` de Susurro en
macOS, antes de escribir el backend de verdad. Unos 30-45 minutos.

El programa no se ha compilado nunca (se escribió sin una Mac a mano). Si `swiftc` falla,
manda el error completo y paramos ahí.

## 1. Compilar

```bash
xcode-select --install          # si no tienes Command Line Tools
cd tools/macos
swiftc -O tap_spike.swift -o tap_spike \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker Info.plist
```

## 2. Ver qué procesos suenan

Abre Chrome, pon un vídeo de YouTube a sonar, y:

```bash
./tap_spike list
```

Anota en qué bundle id aparece `SONANDO` (se espera algo como `com.google.Chrome.helper`).

## 3. Capturar Chrome

Con el vídeo sonando:

```bash
./tap_spike tap com.google.Chrome > far.raw
```

- **¿Salió un aviso de permiso?** ¿Qué decía y a quién se lo pedía (Terminal, tap_spike)?
- Cada segundo imprime una línea con el nivel. Debe moverse con el vídeo. Si dice
  `CEROS EXACTOS`, apúntalo y mira en *Ajustes del Sistema → Privacidad y seguridad →
  Grabación de pantalla y audio del sistema* si aparece Terminal o tap_spike.
- Déjalo 20 segundos y para con Ctrl-C.

Convertir y escuchar:

```bash
python3 -c "import wave; d=open('far.raw','rb').read(); w=wave.open('far.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(d); w.close()"
afplay far.wav
```

¿Se oye limpio, a la velocidad correcta?

## 4. Cambiar de salida a mitad

Vuelve a lanzar la captura del paso 3. Mientras corre, cambia la salida de audio
(auriculares Bluetooth o con cable, o los altavoces) desde el menú de sonido.

- ¿El nivel sigue moviéndose después del cambio, o se queda en cero o se cae el programa?

## 5. Una llamada de verdad

Haz una llamada corta de Meet (con alguien, o con otra cuenta en el móvil) y captura un
minuto con el paso 3. Que la otra persona hable.

- ¿Se oye a la otra persona en `far.wav`?
- ¿Se oye **tu** voz? No debería: el tap recoge lo que Chrome reproduce, no tu micrófono.

## 6. Todo el sistema

```bash
./tap_spike tap --system > sys.raw
```

Lo mismo de 20 segundos. ¿Funciona igual?

## Qué mandar

1. La salida completa de stderr de los pasos 3, 4 y 5 (copiar y pegar la terminal).
2. Respuestas a las preguntas en negrita.
3. `far.wav` del paso 5, si no hay nada privado en él.
4. Versión exacta: `sw_vers` y `swiftc --version`.

## Estado (2026-12-17, Mac mini con macOS 26.3)

Compila con Swift 6.2.3. Probado por SSH reproduciendo un WAV con `afplay`
(`./tap_spike tap --pid <pid>` y `--system`): el tap, el dispositivo agregado, el IO y la
limpieza funcionan, pero el audio llega en **ceros exactos**. Lo más probable es el permiso
de macOS, que por SSH no puede pedirse; falta confirmarlo desde Terminal.app.

Encontrado y corregido: el IO va a la frecuencia del dispositivo de salida (44,1 kHz en los
altavoces de la Mac mini), no a la que dice el tap (48 kHz). Convertir con la del tap daba
~14.700 muestras por segundo, es decir, audio acelerado.
