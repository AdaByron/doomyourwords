#!/usr/bin/env python3
"""
Paso 1 — Graba un diálogo en vivo desde el micrófono y lo transcribe a texto
con Whisper (faster-whisper, 100 % local, sin internet).

Uso:
    python grabar_transcribir.py                      # graba hasta Ctrl+C, guarda dialogo.wav y dialogo.txt
    python grabar_transcribir.py -o sesion1           # sesion1.wav / sesion1.txt
    python grabar_transcribir.py --modelo medium      # modelo más preciso (más lento)
    python grabar_transcribir.py --solo-transcribir dialogo.wav   # salta la grabación

El fichero de texto resultante es la entrada de contar_palabras.py.
"""
import argparse
import queue
import sys
import wave
from pathlib import Path

SAMPLE_RATE = 16000  # Whisper trabaja a 16 kHz mono


def grabar(ruta_wav: Path, dispositivo=None):
    import numpy as np
    import sounddevice as sd

    cola: "queue.Queue[np.ndarray]" = queue.Queue()

    def callback(indata, frames, tiempo, status):
        if status:
            print(status, file=sys.stderr)
        cola.put(indata.copy())

    print("● Grabando... pulsa Ctrl+C para terminar.")
    bloques = []
    try:
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                            device=dispositivo, callback=callback):
            while True:
                bloques.append(cola.get())
    except KeyboardInterrupt:
        print("\n■ Grabación detenida.")

    while not cola.empty():
        bloques.append(cola.get())

    audio = np.concatenate(bloques) if bloques else np.zeros((0, 1), dtype="int16")
    with wave.open(str(ruta_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(audio.tobytes())
    print(f"Audio guardado en {ruta_wav} ({len(audio) / SAMPLE_RATE:.1f} s)")


def transcribir(ruta_wav: Path, ruta_txt: Path, modelo: str, idioma: str):
    from faster_whisper import WhisperModel

    print(f"Cargando modelo Whisper '{modelo}'...")
    model = WhisperModel(modelo, device="auto", compute_type="auto")
    print("Transcribiendo...")
    segmentos, info = model.transcribe(str(ruta_wav), language=None if idioma == "auto" else idioma, vad_filter=True)

    lineas = []
    for seg in segmentos:
        texto = seg.text.strip()
        if texto:
            lineas.append(texto)
            print(f"[{seg.start:7.1f}s] {texto}")

    ruta_txt.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    print(f"Transcripción guardada en {ruta_txt}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-o", "--salida", default="dialogo", help="nombre base de los ficheros (sin extensión)")
    p.add_argument("--modelo", default="small", help="tiny | base | small | medium | large-v3")
    p.add_argument("--idioma", default="es", help="es, ca, en… o 'auto' para detectar")
    p.add_argument("--dispositivo", default=None, help="índice o nombre del micrófono (ver --listar)")
    p.add_argument("--listar", action="store_true", help="lista los dispositivos de audio y sale")
    p.add_argument("--solo-transcribir", metavar="WAV", help="transcribe un wav existente sin grabar")
    args = p.parse_args()

    if args.listar:
        import sounddevice as sd
        print(sd.query_devices())
        return

    if args.solo_transcribir:
        wav = Path(args.solo_transcribir)
        txt = wav.with_suffix(".txt")
    else:
        wav = Path(args.salida).with_suffix(".wav")
        txt = Path(args.salida).with_suffix(".txt")
        disp = args.dispositivo
        if disp is not None and disp.isdigit():
            disp = int(disp)
        grabar(wav, disp)

    transcribir(wav, txt, args.modelo, args.idioma)


if __name__ == "__main__":
    main()
