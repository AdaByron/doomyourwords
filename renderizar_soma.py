#!/usr/bin/env python3
"""
Renderiza un .mid de la obra con DOS motores software inspirados en SOMA:

  * LYRA-8 (canales 1..N-1, las palabras más frecuentes): voces en pares con
    FM cruzada, hyper-LFO (LFO lento × LFO rápido), feedback de fase, drive /
    saturación y doble delay cruzado con feedback saturado. El drone oscuro.
  * TERRA (canales N..16, las palabras menos frecuentes, --terra-desde N,
    por defecto 9): polisinte digital cristalino: FM de 2 operadores con
    ratios de campana, dos capas desafinadas (anchura), brillo que respira
    con un LFO lento, sin drive, y su propio delay más limpio. Las palabras
    raras aparecen como destellos de vidrio sobre la masa del Lyra.

No son emulaciones exactas; son bocetos con la misma estética.

Qué controla cada mensaje MIDI (misma asignación que recomendamos mapear en
OktaDie / Lira-8 / un Lyra-8 físico vía MIDI→CV):
    note on/off     gate de la voz (ataque y liberación lentos, como los sensores)
    velocity        nivel base de la voz
    CC11 expresión  envolvente lenta de la voz (fades)
    CC1  mod        profundidad de la FM cruzada entre las voces del par
    CC74            cantidad de drive y feedback del delay
    aftertouch      profundidad del hyper-LFO (altura + trémolo) / brillo en Terra
    pitch bend      altura (glissandos, vibrato, detune)

Uso:
    python renderizar_soma.py obra.mid -o obra_lyra.mp3
    python renderizar_soma.py obra.mid --maximo 180              # solo 3 min
    python renderizar_soma.py obra.mid --fm 1.5 --drive 1.2 --delay 0.7 --caos 0.6
    python renderizar_soma.py obra.mid --terra-desde 11     # Terra solo en los canales 11-16
    python renderizar_soma.py obra.mid --terra-desde 17     # todo Lyra

Requisitos: pip install mido numpy scipy  (+ ffmpeg para mp3)
"""
import argparse
import math
import subprocess
import wave
from pathlib import Path

import mido
import numpy as np
from scipy.signal import lfilter

SR = 44100
BLOQUE = 441          # 10 ms de control
N_CANALES = 16
PARES = [(0, 1), (2, 3), (4, 5), (6, 7), (8, 9), (10, 11), (12, 13), (14, 15)]


def extraer_controles(ruta, limite_s):
    """Convierte el MIDI en matrices (n_bloques, 16) de controles continuos."""
    mid = mido.MidiFile(str(ruta))
    dur = min(mid.length, limite_s) if limite_s else mid.length
    n = int(math.ceil(dur * SR / BLOQUE)) + 1
    nota = np.full(N_CANALES, 48.0)
    estado = {
        "gate": np.zeros(N_CANALES), "vel": np.zeros(N_CANALES), "expr": np.full(N_CANALES, 127.0),
        "mod": np.zeros(N_CANALES), "filt": np.full(N_CANALES, 64.0), "at": np.zeros(N_CANALES),
        "bend": np.zeros(N_CANALES), "vol": np.full(N_CANALES, 100.0),
    }
    out = {k: np.zeros((n, N_CANALES)) for k in estado}
    out["nota"] = np.full((n, N_CANALES), 48.0)
    t, b_prev = 0.0, 0

    def volcar(b_hasta):
        for k, v in estado.items():
            out[k][b_prev:b_hasta] = v
        out["nota"][b_prev:b_hasta] = nota

    for msg in mid:
        t += msg.time
        if t > dur:
            break
        b = int(t * SR / BLOQUE)
        if b > b_prev:
            volcar(b)
            b_prev = b
        if msg.is_meta:
            continue
        c = msg.channel
        if msg.type == "note_on" and msg.velocity > 0:
            estado["gate"][c] = 1.0
            estado["vel"][c] = msg.velocity
            nota[c] = msg.note
        elif msg.type in ("note_off", "note_on"):
            estado["gate"][c] = 0.0
        elif msg.type == "control_change":
            if msg.control == 11:
                estado["expr"][c] = msg.value
            elif msg.control == 1:
                estado["mod"][c] = msg.value
            elif msg.control == 74:
                estado["filt"][c] = msg.value
            elif msg.control == 7:
                estado["vol"][c] = msg.value
        elif msg.type == "pitchwheel":
            estado["bend"][c] = msg.pitch / 8192.0 * 2.0  # semitonos (rango ±2)
        elif msg.type == "aftertouch":
            estado["at"][c] = msg.value
    volcar(n)
    return out, n


def suavizar(x, segundos_subida, segundos_bajada):
    """Envolvente por bloques: aproximación exponencial con tiempos distintos."""
    y = np.zeros_like(x)
    a_up = math.exp(-BLOQUE / (SR * segundos_subida))
    a_dn = math.exp(-BLOQUE / (SR * segundos_bajada))
    prev = np.zeros(x.shape[1])
    for i in range(x.shape[0]):
        a = np.where(x[i] > prev, a_up, a_dn)
        prev = a * prev + (1 - a) * x[i]
        y[i] = prev
    return y


def render(ruta, limite_s, fm_k, drive_k, delay_k, caos, semilla, terra_desde):
    rng = np.random.default_rng(semilla)
    ctl, n = extraer_controles(ruta, limite_s)
    es_terra = np.arange(N_CANALES) >= (terra_desde - 1)
    es_lyra = ~es_terra

    # Envolventes lentas (sensores del Lyra: ataque y liberación perezosos;
    # Terra: algo más ágil)
    env = np.where(es_terra, suavizar(ctl["gate"], 0.5, 2.5), suavizar(ctl["gate"], 1.2, 3.5))
    expr = suavizar(ctl["expr"] / 127.0, 0.3, 0.3)
    mod = suavizar(ctl["mod"] / 127.0, 0.5, 0.5)
    filt = suavizar(ctl["filt"] / 127.0, 0.5, 1.0)
    at = suavizar(ctl["at"] / 127.0, 0.5, 0.5)
    bend = suavizar(ctl["bend"], 0.05, 0.05)
    vel = ctl["vel"] / 127.0
    vol = ctl["vol"] / 127.0

    # Carácter por voz: afinación "no temperada" (cada voz un poco a su aire),
    # forma de onda, pan y LFOs propios del par
    deriva = rng.uniform(-6, 6, N_CANALES) * caos          # cents
    mezcla_tri = rng.uniform(0.3, 0.7, N_CANALES)          # seno vs triángulo
    pan = np.zeros(N_CANALES)
    for k, (a, b) in enumerate(PARES):
        p = (k - 3.5) / 3.5 * 0.7
        pan[a], pan[b] = p, -p
    lfo_lento = rng.uniform(0.05, 0.3, N_CANALES)
    lfo_rapido = rng.uniform(4.0, 9.0, N_CANALES)
    pareja = np.zeros(N_CANALES, dtype=int)
    for a, b in PARES:
        pareja[a], pareja[b] = b, a

    # Terra: ratios de campana, desafinación entre capas y LFO de brillo
    ratio_t = rng.choice([2.0, 3.0, 3.5, 5.0, 7.0], N_CANALES)
    det_t = rng.uniform(3, 7, N_CANALES)              # cents entre capas
    lfo_brillo = rng.uniform(0.03, 0.12, N_CANALES)
    fase_t2 = rng.uniform(0, 2 * np.pi, N_CANALES)

    fase = rng.uniform(0, 2 * np.pi, N_CANALES)
    fase_fb = np.zeros(N_CANALES)   # feedback de fase de cada voz (asperece el timbre)
    idx = np.arange(1, BLOQUE + 1)

    # Delays: dos líneas cruzadas (L/R) con tiempos no múltiplos
    d1, d2 = int(0.371 * SR), int(0.593 * SR)
    buf = np.zeros((2, max(d1, d2) + BLOQUE * 2))
    wpos = 0
    lp = [np.zeros(1), np.zeros(1)]  # estados del paso-bajo del lazo de feedback

    salida = np.zeros((2, n * BLOQUE), dtype=np.float32)
    env_prev = np.zeros(N_CANALES)

    for i in range(n):
        t0 = i * BLOQUE / SR
        tt = t0 + idx / SR                                            # (B,)
        e = env[i]
        if e.max() < 1e-4 and env_prev.max() < 1e-4 and np.abs(buf).max() < 1e-5:
            env_prev = e
            wpos = (wpos + BLOQUE) % (buf.shape[1])
            continue

        # Hyper-LFO: lento × rápido, profundidad por aftertouch (+ un poco siempre)
        hyper = (np.sin(2 * np.pi * lfo_lento[:, None] * tt) *
                 np.sin(2 * np.pi * lfo_rapido[:, None] * tt))          # (16,B)
        prof = (0.08 + 0.92 * at[i]) * caos
        # Altura
        semis = ctl["nota"][i] + bend[i] + deriva / 100.0
        f0 = 440.0 * 2 ** ((semis - 69) / 12)                             # (16,)
        f = f0[:, None] * (1 + 0.012 * prof[:, None] * hyper)              # (16,B)
        ph = fase[:, None] + 2 * np.pi * np.cumsum(f, axis=1) / SR
        fase = ph[:, -1] % (2 * np.pi)

        # Osciladores: seno/triángulo con feedback de fase (aspereza)
        puro = np.sin(ph + 0.35 * caos * fase_fb[:, None])
        fase_fb = puro[:, -1]
        # FM cruzada dentro del par, profundidad por CC1
        prof_fm = (mod[i] * 3.5 * fm_k + 0.15 * caos)[:, None]
        ph_fm = ph + prof_fm * puro[pareja]
        seno = np.sin(ph_fm)
        tri = (2 / np.pi) * np.arcsin(np.clip(np.sin(ph_fm), -1, 1))
        osc = (1 - mezcla_tri[:, None]) * seno + mezcla_tri[:, None] * tri

        # ---- motor TERRA (FM 2 operadores, dos capas, brillo que respira) ----
        brillo = 0.6 + 0.4 * np.sin(2 * np.pi * lfo_brillo[:, None] * tt)
        indice = (0.4 + 2.2 * mod[i] + 1.5 * at[i])[:, None] * brillo
        capa1 = np.sin(ph + indice * np.sin(ratio_t[:, None] * ph))
        ph2 = fase_t2[:, None] + 2 * np.pi * np.cumsum(f * 2 ** (det_t[:, None] / 1200), axis=1) / SR
        fase_t2 = ph2[:, -1] % (2 * np.pi)
        capa2 = np.sin(ph2 + indice * 0.8 * np.sin(ratio_t[:, None] * ph2 + 0.7))
        terra = 0.55 * capa1 + 0.45 * capa2
        osc = np.where(es_terra[:, None], terra, osc)

        # Amplitud: envolvente lenta interpolada dentro del bloque × expresión × trémolo del hyper-LFO
        ramp = env_prev[:, None] + (e - env_prev)[:, None] * (idx / BLOQUE)
        env_prev = e
        amp = ramp * (vel[i] * expr[i] * vol[i])[:, None] * (1 + 0.35 * prof[:, None] * hyper)
        voz = osc * amp * 0.28                                             # (16,B)

        # Mezcla estéreo por motor
        izq = ((1 - pan) / 2)[:, None]
        der = ((1 + pan) / 2)[:, None]
        vl, vt = voz * es_lyra[:, None], voz * es_terra[:, None]
        mezcla = np.stack([(vl * izq).sum(0), (vl * der).sum(0)])          # (2,B)
        mezcla_t = np.stack([(vt * izq).sum(0), (vt * der).sum(0)]) * 0.8

        # Drive (solo Lyra): saturación asimétrica controlada por CC74 (media)
        g = 1.0 + 7.0 * drive_k * float(filt[i][es_lyra].mean() if es_lyra.any() else 0.5)
        x = mezcla * g
        x = np.tanh(x + 0.15 * x * x) / math.tanh(g * 0.35 + 0.65)
        x = x + mezcla_t                                                   # Terra entra limpio

        # Delay doble cruzado con feedback filtrado y saturado
        r1 = (wpos - d1) % buf.shape[1]
        r2 = (wpos - d2) % buf.shape[1]
        tap1 = np.take(buf[0], (r1 + np.arange(BLOQUE)) % buf.shape[1])
        tap2 = np.take(buf[1], (r2 + np.arange(BLOQUE)) % buf.shape[1])
        fb = 0.35 + 0.55 * delay_k * float(filt[i].mean())
        a_lp = 0.25  # paso-bajo de un polo en el lazo de feedback (estado continuo)
        f1, z1 = lfilter([a_lp], [1, -(1 - a_lp)], tap1, zi=lp[0])
        f2, z2 = lfilter([a_lp], [1, -(1 - a_lp)], tap2, zi=lp[1])
        lp = [z1, z2]
        escribe0 = np.tanh(x[0] + fb * f2)   # cruzado: L recibe de R y viceversa
        escribe1 = np.tanh(x[1] + fb * f1)
        wi = (wpos + np.arange(BLOQUE)) % buf.shape[1]
        buf[0, wi] = escribe0
        buf[1, wi] = escribe1
        wpos = (wpos + BLOQUE) % buf.shape[1]

        y = np.stack([x[0] + 0.6 * delay_k * f1 * 0.9, x[1] + 0.6 * delay_k * f2 * 0.9])
        salida[:, i * BLOQUE:(i + 1) * BLOQUE] = y

    # Limitador suave y normalización
    pico = np.abs(salida).max() or 1.0
    salida = np.tanh(salida / pico * 1.4) / math.tanh(1.4) * 0.92
    return salida


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("midi", type=Path)
    p.add_argument("-o", "--salida", type=Path, default=None, help=".wav o .mp3 (mp3 necesita ffmpeg)")
    p.add_argument("--maximo", type=float, default=None, help="segundos máximos a renderizar")
    p.add_argument("--fm", type=float, default=1.0, help="escala de la FM cruzada (CC1)")
    p.add_argument("--drive", type=float, default=1.0, help="escala del drive (CC74)")
    p.add_argument("--delay", type=float, default=1.0, help="escala del delay y su feedback (CC74)")
    p.add_argument("--caos", type=float, default=0.6, help="0..1: deriva de afinación, hyper-LFO y aspereza")
    p.add_argument("--semilla", type=int, default=1)
    p.add_argument("--terra-desde", type=int, default=9,
                   help="primer canal (1-16) que usa el motor Terra; 17 = todo Lyra")
    args = p.parse_args()

    salida = args.salida or args.midi.with_name(args.midi.stem + "_lyra.mp3")
    audio = render(args.midi, args.maximo, args.fm, args.drive, args.delay, args.caos, args.semilla, args.terra_desde)
    pcm = (audio.T * 32767).astype(np.int16)  # (N,2)

    wav = salida if salida.suffix == ".wav" else salida.with_suffix(".wav")
    with wave.open(str(wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())
    if salida.suffix != ".wav":
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-b:a", "192k", str(salida)], check=True)
        wav.unlink()
    print(f"Audio guardado en {salida}  ({pcm.shape[0] / SR / 60:.1f} min)")


if __name__ == "__main__":
    main()
