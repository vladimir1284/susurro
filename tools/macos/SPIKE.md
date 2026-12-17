# Prueba en Mac: capturar el micrófono y el audio de la llamada

Objetivo: comprobar que `susurro-mac-audio` captura bien en un Mac de verdad, antes de dar
macOS por soportado. Unos 30-45 minutos. Necesita macOS 14.2 o posterior.

## 1. Compilar

```bash
xcode-select --install          # si no tienes Command Line Tools
tools/macos/build.sh
cd tools/macos
```

## 2. Ver qué hay

Abre Chrome, pon un vídeo de YouTube a sonar, y:

```bash
./susurro-mac-audio list | python3 -m json.tool
```

Anota: qué entradas (`inputs`) aparecen, y qué bundle id de Chrome tiene `"playing": true`
(se espera algo como `com.google.Chrome.helper`).

## 3. El audio de Chrome

Con el vídeo sonando:

```bash
./susurro-mac-audio tap --bundle com.google.Chrome --stats > far.raw
```

- **¿Salió un aviso de permiso?** ¿Qué decía y a quién se lo pedía (Terminal,
  susurro-mac-audio)?
- Cada segundo imprime una línea con el nivel. Debe moverse con el vídeo, y las muestras
  deben rondar las 16000 por segundo. Si dice `EXACT ZEROS`, apúntalo y mira en *Ajustes
  del Sistema → Privacidad y seguridad → Grabación de pantalla y audio del sistema* si
  aparece Terminal o susurro-mac-audio.
- Déjalo 20 segundos y para con Ctrl-C.

Convertir y escuchar:

```bash
python3 -c "import wave,sys; d=open(sys.argv[1],'rb').read(); w=wave.open(sys.argv[2],'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(d); w.close()" far.raw far.wav
afplay far.wav
```

¿Se oye limpio, a la velocidad correcta?

## 4. El micrófono

```bash
./susurro-mac-audio mic default --stats > mic.raw
```

Habla 10 segundos. **¿Pidió permiso de micrófono? ¿Se mueve el nivel?** Conviértelo como
arriba (`mic.raw mic.wav`) y escúchalo.

## 5. Cambiar de salida a mitad

Vuelve a lanzar el paso 3. Mientras corre, cambia la salida de audio (auriculares Bluetooth
o con cable, o los altavoces) desde el menú de sonido.

- **Se espera que el programa termine con `default output changed`** (código 75): Susurro
  lo reabre solo sobre la nueva salida. ¿Es lo que pasa?

## 6. Una llamada de verdad

Haz una llamada corta de Meet (con alguien, o con otra cuenta en el móvil) y captura un
minuto con el paso 3. Que la otra persona hable.

- **¿Se oye a la otra persona en `far.wav`?**
- **¿Se oye tu voz?** No debería: el tap recoge lo que Chrome reproduce, no tu micrófono.

## Qué mandar

1. La salida completa de la terminal de los pasos 3 a 6.
2. Las respuestas a las preguntas en negrita.
3. `far.wav` del paso 6, si no hay nada privado en él.
4. Las versiones exactas: `sw_vers` y `swiftc --version`.

## Estado (2026-12-17, Mac mini con macOS 26.3)

**Funciona.** Con un micrófono fifine conectado: el micrófono da nivel (ruido de fondo de una
sala callada; falta probarlo con alguien hablando) y el tap del sistema capturó `jfk.wav`
reproducido con `afplay`, que whisper-cli transcribió palabra por palabra con los tiempos
bien. Arranca en ~0,1 s y da ~16.000 muestras por segundo.

Lo que costó:

- **El permiso se pedía a nombre de la app de terminal.** macOS atribuye los permisos de
  micrófono y de audio del sistema al proceso *responsable*, no al binario. Desde Warp se
  rechazaba sin diálogo (Warp no declara `NSAudioCaptureUsageDescription`) y por SSH estaba
  prohibido preguntar: de ahí los ceros exactos. Ahora el helper se relanza a sí mismo como
  su propio responsable (`responsibility_spawnattrs_setdisclaim`, privada pero estable), y el
  diálogo sale a nombre de `susurro-mac-audio` con los textos de su `Info.plist`. Una vez
  concedido, funciona también por SSH.
- **El IO va a la frecuencia del dispositivo de salida** (44,1 kHz en los altavoces de la
  Mac mini), no a la que dice el tap (48 kHz). Convertir con la del tap daba ~14.700
  muestras por segundo, es decir, audio acelerado.

Sin comprobar: si recompilar el helper (firma ad hoc nueva) hace que macOS vuelva a pedir
los permisos.
