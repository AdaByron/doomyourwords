#!/usr/bin/env python3
"""
Extra — Renderiza un .mid a audio (wav/mp3) sin DAW, con FluidSynth y un
SoundFont General MIDI. Sirve para escuchar un boceto rápido; el sonido final
lo dará tu sinte (OktaDie, Lira-8, Lyra-8...).

Uso:
    python renderizar_preview.py obra.mid -o obra.mp3
    python renderizar_preview.py obra.mid --sf2 /ruta/a/soundfont.sf2 --maximo 180   # solo los 3 primeros minutos

Requisitos: pip install pyfluidsynth mido ; brew install fluid-synth ffmpeg (macOS)
SoundFont: cualquier .sf2 GM (p. ej. GeneralUser GS o FluidR3_GM).
"""
import argparse
import subprocess
import wave
from pathlib import Path

import mido
import numpy as np

SR = 44100
SF2_POR_DEFECTO = ["/usr/share/sounds/sf2/FluidR3_GM.sf2", "/usr/share/sounds/sf2/default-GM.sf2",
                   "/usr/share/sounds/sf2/TimGM6mb.sf2", "/usr/local/share/fluidsynth/GeneralUser.sf2"]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("midi", type=Path)
    p.add_argument("-o", "--salida", type=Path, default=None, help=".wav o .mp3 (mp3 necesita ffmpeg)")
    p.add_argument("--sf2", type=Path, default=None)
    p.add_argument("--maximo", type=float, default=None, help="segundos máximos a renderizar")
    p.add_argument("--ganancia", type=float, default=0.5)
    args = p.parse_args()

    import fluidsynth  # pyfluidsynth

    sf2 = args.sf2 or next((Path(s) for s in SF2_POR_DEFECTO if Path(s).exists()), None)
    if not sf2:
        raise SystemExit("No encuentro ningún SoundFont .sf2; indícalo con --sf2")
    salida = args.salida or args.midi.with_suffix(".mp3")

    fs = fluidsynth.Synth(samplerate=SR, gain=args.ganancia)
    sfid = fs.sfload(str(sf2))
    for ch in range(16):
        fs.program_select(ch, sfid, 0, 0)

    mid = mido.MidiFile(str(args.midi))
    limite = args.maximo if args.maximo else mid.length + 2.0
    bloques, t = [], 0.0
    for msg in mid:  # mido ya mezcla pistas y convierte a segundos
        if msg.time > 0:
            dt = min(msg.time, max(0.0, limite - t))
            n = int(round(dt * SR))
            if n > 0:
                bloques.append(fs.get_samples(n))
            t += msg.time
            if t >= limite:
                break
        if msg.is_meta:
            continue
        c = msg.channel
        if msg.type == "note_on" and msg.velocity > 0:
            fs.noteon(c, msg.note, msg.velocity)
        elif msg.type in ("note_off", "note_on"):
            fs.noteoff(c, msg.note)
        elif msg.type == "control_change":
            fs.cc(c, msg.control, msg.value)
        elif msg.type == "program_change":
            fs.program_change(c, msg.program)
        elif msg.type == "pitchwheel":
            fs.pitch_bend(c, msg.pitch)
        elif msg.type == "aftertouch":
            fs.channel_pressure(c, msg.value) if hasattr(fs, "channel_pressure") else None
    # cola de 3 s para los releases
    bloques.append(fs.get_samples(SR * 3))
    fs.delete()

    audio = np.concatenate(bloques).astype(np.int16)  # estéreo entrelazado
    wav = salida if salida.suffix == ".wav" else salida.with_suffix(".wav")
    with wave.open(str(wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(audio.tobytes())
    if salida.suffix != ".wav":
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-b:a", "160k", str(salida)], check=True)
        wav.unlink()
    print(f"Audio guardado en {salida}  ({len(audio) / 2 / SR / 60:.1f} min, SoundFont {sf2.name})")


if __name__ == "__main__":
    main()
