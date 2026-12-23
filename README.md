# Diálogo → drone

Proyecto artístico en tres pasos: un diálogo grabado en vivo se transcribe,
se cuentan las palabras de un diccionario y esas frecuencias se convierten en
una pieza MIDI de 30 minutos con carácter de drone épico, oscuro y experimental.

```
micrófono ──▶ dialogo.txt ──▶ frecuencias.txt ──▶ obra.mid
   (1)              (2)              (3)
```

## Instalación

```bash
python3.12 -m venv .venv && source .venv/bin/activate   # usa Python 3.12: para 3.13+ faltan binarios
pip install -r requirements.txt
```

En macOS `sounddevice` necesita PortAudio: `brew install portaudio`.
La primera vez, `faster-whisper` descarga el modelo (≈ 500 MB para `small`);
después funciona sin internet.

## Interfaz web (recomendado)

```bash
python app.py            # abre http://127.0.0.1:8765 en tu navegador (modelo base, el ágil)
python app.py --modelo small   # más preciso, el doble de lento: solo si el pase baja de 2 s
python app.py --bufer 5        # bloques de 5 s en vez de 10 (más reactivo, más carga de CPU)
```

Una página local con los tres pasos: arrastras un audio (o grabas desde el
micrófono: el audio se acumula en continuo y se transcribe con una ventana
deslizante y marcas de tiempo por palabra, de modo que nada se pierde en los
cortes y el contador avanza cada pocos segundos; el idioma se detecta una vez
y se fija para la sesión; mientras grabas, el panel de audio muestra la
transcripción en vivo con las palabras del diccionario subrayadas), editas el diccionario,
ves el contador subir en tiempo real (mientras grabas, el panel de audio
muestra el retraso real respecto al micrófono y lo que tarda cada pase de
Whisper; en un Mac Intel, si el pase pasa de 2 s, lanza la app con
`--modelo base`, que es el doble de rápido) con la fila, el sinte (Lyra-8 / Terra),
la nota y los Hz que le tocarán a cada palabra, ajustas la obra (duración,
tónica, intensidad, detune, capas, primera fila Terra...) y descargas el MIDI
listo para el DAW, además de `frecuencias.txt` y la transcripción. Todo corre
en tu Mac; el audio no sale de tu máquina. El modelo Whisper se descarga la
primera vez (≈ 500 MB para `small`). El micrófono requiere que el navegador
tenga permiso; Safari y Chrome lo piden al pulsar Grabar. Mientras grabas, el
panel de audio muestra una animación pixelada que reacciona al nivel del
micrófono; el icono del contador lo pone a pantalla completa con todas las
palabras a la vista en columnas y un panel flotante (arrastrable) con la
grabación y un botón de parar.

Interfaz: aspecto. El fondo es una ilustración incrustada en `interfaz/index.html`
(cover, fija, anclada arriba), la interfaz empieza a 180 px del borde superior
con 80 px de margen lateral, los títulos de sección son SVG (también dentro del
html) y los botones miden 42 px con Gidugu 24. Para cambiar el fondo basta con
sustituir el `data:image/png;base64,...` de la regla `body { background: ... }`.

Los scripts de abajo hacen lo mismo desde la terminal.

## 1. Grabar y transcribir

```bash
python grabar_transcribir.py -o sesion1        # habla; Ctrl+C para terminar
python grabar_transcribir.py --listar          # ver micrófonos disponibles
python grabar_transcribir.py --modelo medium   # más precisión, más lento
python grabar_transcribir.py --solo-transcribir sesion1.wav
```

Genera `sesion1.wav` y `sesion1.txt`.

## 2. Contar palabras

```bash
python contar_palabras.py sesion1.txt diccionario.txt -o frecuencias.txt
```

`diccionario.txt`: una entrada por línea (`#` para comentarios). Varias formas
separadas por comas cuentan como una sola entrada con el nombre de la primera
(`cos, cossos, cuerpo, cuerpos`), útil para plurales, variantes y charlas
bilingües; `ejemplos/diccionario_cos_resistencia.txt` es un ejemplo
catalán/castellano. Con audio en varios idiomas lanza la app o los scripts
con `--idioma auto`.
Salida en formato `<palabra>: <contador>`, ordenada de mayor a menor.
Por defecto la coincidencia es aproximada: tildes indiferentes, plurales y
género ("arte" cuenta "artes", "cos" cuenta "cossos" pero no "cosa") y una
letra de diferencia en formas de 6+ letras (errores de transcripción).
`--exacto` la desactiva; en la app es la casilla "coincidencia aproximada".
Opciones: `--incluir-ceros` (lista también las palabras que no aparecen),
`--sin-acentos` (ignora tildes al comparar en modo exacto).

## 3. Generar la obra MIDI

```bash
python generar_midi.py frecuencias.txt -o obra.mid
```

Reglas:

- Cada fila → un canal MIDI (solo las 16 primeras filas).
- Duración total: 30 minutos (`--minutos` para cambiarla).
- Cada canal toca **una sola nota fija** durante toda la obra.
- El contador fija la **presencia en tiempo** de la nota:
  - `--modo max` (por defecto): la palabra más frecuente suena los 30 min
    completos y actúa de drone base; el resto proporcionalmente.
  - `--modo sum`: reparto literal, los contadores se reparten los 30 min.
- La presencia se divide en segmentos largos con fade-in/out de 20 s
  (CC11 expresión, `--rampa`), de modo que las notas se solapan formando
  acordes lentos.

Paleta armónica (modo frigio/menor sobre D por defecto, `--tonica` para
transponer): las filas más frecuentes reciben fundamental, quinta y octavas en
el grave; las más raras, los colores tensos (2ª menor frigia, 6ª menor,
tritono) en el agudo. Todas las notas comparten escala, así que cualquier
simultaneidad es consonante dentro del color oscuro.

Opciones útiles:

- `--tonica 50` (D3, por defecto) fija la fundamental; 38 (D2) es más
  subterráneo pero muchos sintes y altavoces no llegan; 62 (D4) si quieres
  todo más presente.
- `--detune 8` desafina cada canal unos cents al azar (pitch bend) → batidos
  lentos, muy drone.
- `--semilla N` cambia la distribución temporal manteniendo las reglas.
- `--estilo doom` (Sunn O))) ): paleta de power chords (quintas y octavas en
  las filas fuertes, roces de 2ª menor y tritono en las raras), y cada palabra
  entra en golpes largos reatacados (12-50 s) con ataque fuerte, valle y
  crescendo de ampli (CC11), drive y feedback que saltan y trepan (CC74, CC1),
  respiración (aftertouch) y dive bombs de ½, 1 o 2 semitonos al final de
  algunos golpes. Entre golpes hay un respiro corto, así que la presencia
  efectiva queda un 2-3 % por debajo del contador. Prueba `--tonica 45`.
- `--pistas 8` agrupa las filas de dos en dos (1+2, 3+4…) en 8 pistas, para
  DAWs limitados como Ableton Live Lite. Cada palabra conserva su nota y su
  presencia; la pareja comparte canal y, por tanto, la modulación.
- `--sin-canal-10` evita el canal 10 (percusión en General MIDI) si vas a
  usar un sintetizador GM; entonces se usan 15 filas.

Sintes: `--sinte-a` suena en las palabras frecuentes (filas 1..`--corte`,
por defecto 8) y `--sinte-b` en las raras; `--corte 16` pone el mismo sinte en
toda la obra. Catálogo: `lyra` (Lyra-8 / OktaDie), `terra`, `vital`, `dexed`,
`organo`, `pad`. Cada sinte etiqueta sus pistas (`[VITAL] palabra (n)`),
escribe su mapeo de CC en el nombre de instrumento y lleva un programa General
MIDI de respaldo sostenido para que suene algo hasta que asignes el plugin en
el DAW (un MIDI no puede contener el sonido del sinte). `--programa N` fuerza
un instrumento GM en todas las pistas; `--rampa 0` elimina los fundidos (CC11).

### Capas de intensidad: `--capas`

Para que la obra sea más experimental, agresiva y dinámica sin dejar de ser un
drone, el generador tiene dos capas, **activas por defecto** con intensidad
0.8 (`--capas arco`, `--capas mod`, `--capas ninguna` para el drone puro;
`--intensidad 0..1` regula cuánto muerden):

- **arco** — macro-forma dramática en los 30': apertura casi vacía,
  acumulaciones, un clímax (minuto ~23) donde coinciden los tonos tensos con
  todo abierto, y colapso final al sub-drone. Desplaza los segmentos (no su
  duración total) y modula el techo de expresión.
- **mod** — modulación agresiva: glissando de llegada desde abajo (pitch
  bend), CC1 (mod/FM) que crece y se desboca en el clímax, CC74 (filtro) que
  se abre con la energía, aftertouch y vibrato de altura.
  Con OktaDie/Lira-8 mapea CC1 a FM o hyper-LFO y CC74 al drive/delay
  feedback para que la cosa se retuerza de verdad.

Ninguna capa cambia la regla básica: la altura de cada canal y su presencia
total en tiempo siguen siendo las de la fila. Los fades se mantienen siempre.

### Escuchar un boceto sin DAW: motores Lyra-8 + Terra

```bash
pip install mido numpy scipy      # + ffmpeg para mp3
python renderizar_soma.py obra.mid -o obra_soma.mp3
python renderizar_soma.py obra.mid --maximo 180 --terra-desde 11 --caos 0.8
```

`renderizar_soma.py` es un sintetizador software con dos motores inspirados
en SOMA, repartidos por filas:

- **Lyra-8** (canales 1 a `--terra-desde`−1, las palabras más frecuentes):
  voces en pares con FM cruzada (CC1), hyper-LFO (aftertouch), feedback de
  fase, drive y doble delay cruzado con feedback saturado (CC74). Es la masa
  del drone.
- **Terra** (canales desde `--terra-desde`, por defecto 9, las palabras
  menos frecuentes): polisinte digital cristalino, FM de dos operadores con
  ratios de campana, dos capas desafinadas, brillo que respira, sin drive.
  Las palabras raras aparecen como destellos de vidrio sobre el drone.

No son emulaciones exactas, pero sí la estética. `ejemplos/previews/` trae
bocetos de 3 minutos renderizados así. (`renderizar_preview.py` sigue ahí
por si quieres un render General MIDI plano con FluidSynth.)

### GarageBand

1. Crea un proyecto vacío y arrastra `obra.mid` a la zona de pistas.
2. Acepta importar el tempo (60 BPM) si lo pregunta.
3. Si alguna pista no suena, abre su Biblioteca y elige un instrumento que
   sostenga (Synthesizer → Pad, Vintage Organ, Orchestral → Strings).
   Un piano se apaga a los pocos segundos.
4. Sube el volumen maestro: las notas graves (D1, A1) necesitan altavoces o
   auriculares con buena respuesta en graves.

### Directo con Ableton Live Suite: plantilla + un fichero por pista

La idea: todo lo que requiere ratón (instrumentos, efectos, mapeos) se hace
una sola vez en una plantilla; la noche del concierto solo hay que escuchar,
descargar y soltar.

1. **Plantilla.** Un Live Set con 8 (o 16) pistas MIDI, cada una con su rack de
   Drone Lab y, delante, un **Expression Control** (Max for Live) mapeado:
   *Mod* (CC1) → feedback/wobble, *Press* (aftertouch) → Volume o Rising Wind
   con Output Range 100 %, *Slide* (CC74) → drive/filtro si tu versión lo lee.
   En el sinte de dentro del rack, rango de pitch bend a **2 st**. Guarda con
   `File → Save Live Set as Template` o como `plantilla_dialogo.als`.
2. **Exportar.** En la app vienen ya por defecto: estilo *doom*, pistas *8*,
   destino **ableton** y la casilla **un archivo por pista (zip)**. Desde la terminal:
   `python generar_midi.py frecuencias.txt --estilo doom --pistas 8 --destino ableton --separar`.
   El destino *ableton* pliega la expresión (CC11: fades, crescendos de ampli)
   en el aftertouch y en la velocity, que es lo que leen Expression Control y
   los sintes nativos de Live sin mapear nada; CC1, CC74 y el pitch bend van
   tal cual. Además, cada nota que arranca con la pista en silencio entra con
   la presión en rampa de 150 ms (nada de saltos: sin clics) y la obra empieza
   en el segundo 0.3, no en el tick 0.
3. **Soltar.** Descomprime el zip, selecciona los 8 ficheros `01_…mid` …
   `08_…mid` en el Finder y arrástralos **sobre la pista 1** del Arrangement
   (con los clips de la noche anterior borrados): Live los reparte en pistas
   consecutivas ya existentes, cada una con su instrumento y sus mapeos. Si
   sueltas el fichero completo de 8 pistas, Live crea 8 pistas nuevas sin
   instrumento. Si Live pregunta por importar el tempo, di que no (la
   plantilla ya está a 60 BPM).
4. Play. La automatización dibujada en las pistas de la plantilla (macros,
   volumen) sigue activa y se suma a la dinámica que trae el MIDI.

### Sonar como un Lyra-8

El Lyra-8 (y sus clones) no es un sinte "de teclado": tiene 8 voces con su
propio potenciómetro de afinación, FM cruzada entre voces, hyper-LFO, delay
y distorsión. Dos caminos:

Para la versión final en tu DAW, con los sintes de verdad (filas 1-8 en el
Lyra-8/OktaDie, filas 9-16 en el Terra o un polisinte cristalino):

- **OktaDie** (Diego Capoccitti, AU/VST3, ≈ 10 $): inspirado en el Lyra-8 y
  **responde a notas MIDI con su altura**, pitch bend y aftertouch. Pon una
  instancia en cada pista de GarageBand/Logic y las notas fijas del fichero
  ya suenan en la altura correcta; sube el feedback del delay y el drive.
- **Lira-8** (Mike Moreno DSP, AU/VST, gratis/donación): emulación fiel en
  Pure Data. Las notas MIDI solo *disparan* los sensores; la altura la fija
  cada potenciómetro de voz. Por eso `generar_midi.py` imprime la nota y su
  frecuencia en Hz (columna "altura / Hz"): afina a mano cada voz a esa
  frecuencia. Como son 8 voces por instancia, usa dos instancias (filas 1-8
  y 9-16).

Si usas el Lyra-8 físico, el mismo listado de Hz sirve para afinarlo de oído
o con afinador, y el MIDI de la obra puede disparar las voces vía un
conversor MIDI→CV/gate. El Terra físico se puede tocar por MIDI (notas) y
recibe las filas 9-16 tal cual; CC1 y aftertouch van bien mapeados al
parámetro de timbre/brillo del algoritmo elegido.

## Ejemplo incluido

`ejemplos/` contiene un diálogo de prueba, su fichero de frecuencias y las
obras de 30 min generadas con cada configuración (`obra_arco_mod.mid` —la
versión por defecto—, `obra_arco_mod_lyra_terra_D3.mid` y `_D4.mid` —la misma,
etiquetada por sinte, con tónica D3 o D4—, `obra_arco.mid`, `obra_mod.mid`, `obra_drone.mid`),
más bocetos de 3 min en mp3 en `ejemplos/previews/`.
