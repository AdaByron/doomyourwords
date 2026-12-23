#!/usr/bin/env python3
"""
Paso 3 — Convierte el fichero de frecuencias (`palabra: contador`, ordenado de
mayor a menor) en un fichero MIDI 1.0 (formato 1, una pista por canal).

Reglas de la obra
-----------------
* Cada fila del fichero es un canal MIDI (1..16). Solo se usan las 16 primeras.
* La obra dura 30 minutos (configurable con --minutos).
* Cada fila tiene una ÚNICA nota fija durante toda la composición.
* El contador de la fila determina cuánto tiempo está presente esa nota.
  - modo "max" (por defecto): presencia = contador / contador_máximo × duración.
    La palabra más frecuente suena los 30 minutos enteros -> es el DRONE base.
  - modo "sum": presencia = contador / suma_de_contadores × duración.
* La presencia se reparte en varios segmentos largos con entradas y salidas
  lentas (CC11 expresión), de modo que las notas se solapan y forman acordes.

Capas de intensidad (--capas)
-----------------------------
  arco   Macro-forma dramática: apertura vacía, acumulaciones, clímax donde
         coinciden los tonos tensos con todo abierto, y colapso final al sub-
         drone. Desplaza los segmentos (no su duración total) y modula el techo
         de expresión durante toda la obra.
  mod    Modulación agresiva: glissandos que llegan a la nota desde abajo
         (pitch bend), CC1 (mod/FM) que se desboca, CC74 (filtro) que se abre
         con la energía, aftertouch, y vibrato de altura en el clímax.
  Ninguna capa altera la regla básica: la altura objetivo de cada canal y su
  presencia total en tiempo siguen siendo las de la fila.

Paleta: drone épico, oscuro y experimental
------------------------------------------
Modo frigio / menor sobre la tónica (D por defecto). Las filas más frecuentes
reciben los sonidos estables (fundamental, quinta, octavas) en el grave; las
más raras, los colores tensos (2ª menor, 6ª menor, tritono) en el agudo.

Uso:
    python generar_midi.py frecuencias.txt -o obra.mid
    python generar_midi.py frecuencias.txt -o obra.mid --intensidad 1.0 --detune 8
    python generar_midi.py frecuencias.txt -o obra.mid --sinte-a vital --sinte-b dexed --corte 10
    python generar_midi.py frecuencias.txt -o obra.mid --capas ninguna   # drone puro
"""
import argparse
import re
import math
import random
from pathlib import Path

import mido
from mido import Message, MetaMessage, MidiFile, MidiTrack

TICKS_POR_NEGRA = 480
BPM = 60  # 1 negra = 1 segundo -> 1 tick = 1/480 s

#                     nombre                 interv.  velocity
PALETA = [
    ("fundamental grave (sub)",  -12, 100),
    ("fundamental",                0,  96),
    ("quinta",                     7,  88),
    ("octava",                    12,  80),
    ("quinta grave",              -5,  84),
    ("3ª menor",                  15,  72),
    ("doble octava",              24,  68),
    ("quinta aguda",              19,  70),
    ("7ª menor",                  22,  62),
    ("3ª menor aguda",            27,  60),
    ("6ª menor (sombra)",         20,  58),
    ("4ª justa",                  17,  60),
    ("2ª menor frigia (tensión)", 25,  52),
    ("quinta muy aguda",          31,  56),
    ("tritono (experimental)",    18,  46),
    ("fundamental muy aguda",     36,  50),
]

# Paleta "doom" (Sunn O))) ): power chords, sin terceras en las filas fuertes.
# Las filas más frecuentes = fundamental, quinta y octavas en el registro más grave.
#                     nombre                 interv.  velocity
PALETA_DOOM = [
    ("fundamental (sub)",         -12, 127),
    ("quinta grave",               -5, 120),
    ("fundamental",                 0, 124),
    ("quinta",                      7, 116),
    ("octava",                     12, 110),
    ("quinta aguda",               19, 104),
    ("doble octava",               24,  98),
    ("quinta sub",                -17, 118),
    ("2ª menor (roce)",             1,  96),
    ("tritono",                     6,  92),
    ("3ª menor",                    3,  94),
    ("7ª menor",                   10,  90),
    ("2ª menor aguda",             13,  86),
    ("3ª menor aguda",             15,  84),
    ("tritono agudo",              18,  80),
    ("6ª menor",                    8,  82),
]

# Catálogo de sintes: etiqueta de pista, programa General MIDI de respaldo y
# mapeo de controladores (se escribe en el nombre de instrumento de la pista).
SINTES = {
    "lyra":   {"nombre": "LYRA-8",  "programa": 19,
               "mapeo": "LYRA-8/OktaDie | CC1=FM cruzada CC74=drive+delay fb AT=hyper-LFO CC11=expr PB=gliss"},
    "terra":  {"nombre": "TERRA",   "programa": 98,
               "mapeo": "TERRA | CC1=timbre/indice FM AT=brillo CC74=delay CC11=expr PB=gliss"},
    "vital":  {"nombre": "VITAL",   "programa": 89,
               "mapeo": "VITAL | CC1=wavetable pos/FM CC74=filtro/drive AT=macro CC11=expr PB=gliss"},
    "dexed":  {"nombre": "DEXED",   "programa": 11,
               "mapeo": "DEXED | CC1=LFO/mod depth CC74=brillo (learn) AT=aftertouch CC11=expr PB=gliss"},
    "organo": {"nombre": "ORGANO",  "programa": 19, "mapeo": "GM organo de iglesia | CC1 CC74 AT CC11 PB"},
    "pad":    {"nombre": "PAD",     "programa": 89, "mapeo": "GM pad calido | CC1 CC74 AT CC11 PB"},
}

# Arco dramático: (posición 0..1, energía 0..1)
ARCO = [(0.00, 0.10), (0.12, 0.25), (0.28, 0.60), (0.38, 0.30), (0.52, 0.70),
        (0.66, 0.92), (0.76, 1.00), (0.83, 0.55), (0.90, 0.20), (1.00, 0.04)]

NOMBRES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def clamp(v, lo=0, hi=127):
    return max(lo, min(hi, int(round(v))))


def nombre_nota(n, cents=0.0):
    hz = 440.0 * 2 ** ((n - 69 + cents / 100.0) / 12)
    return f"{NOMBRES[n % 12]}{n // 12 - 1:<2} {hz:7.2f} Hz"


def seg_a_ticks(s):
    return int(round(s * TICKS_POR_NEGRA * BPM / 60))


def leer_frecuencias(ruta: Path):
    filas = []
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        if ":" not in linea:
            continue
        palabra, _, cont = linea.rpartition(":")
        palabra, cont = palabra.strip(), cont.strip()
        if palabra and cont.isdigit() and int(cont) > 0:
            filas.append((palabra, int(cont)))
    filas.sort(key=lambda f: -f[1])
    return filas[:16]


# ----------------------------------------------------------------------------
# Forma
# ----------------------------------------------------------------------------
class Forma:
    """Energía E(t) de la obra, t en segundos. Sin capa 'arco' es plana."""

    def __init__(self, total_s, arco: bool):
        self.total = total_s
        self.arco = arco

    def E(self, t):
        if not self.arco:
            return 0.6
        x = max(0.0, min(1.0, t / self.total))
        for (x0, y0), (x1, y1) in zip(ARCO, ARCO[1:]):
            if x0 <= x <= x1:
                return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
        return ARCO[-1][1]


def partes(rng, suma, k, minimo):
    libre = suma - k * minimo
    cortes = sorted(rng.random() for _ in range(k - 1))
    pesos = [b - a for a, b in zip([0.0] + cortes, cortes + [1.0])]
    return [minimo + libre * p for p in pesos]


def repartir_segmentos(rng, forma, fila_idx, total_s, presencia_s, n_seg, min_seg=8.0):
    """[(inicio, duración)] sin solapes, que suman presencia_s.
    Con 'arco', las filas tensas se concentran donde la energía es alta."""
    if presencia_s >= total_s - 0.5:
        return [(0.0, total_s)]
    n_seg = max(1, min(n_seg, int(presencia_s // min_seg) or 1))
    duraciones = partes(rng, presencia_s, n_seg, min_seg)

    if not forma.arco:
        huecos = partes(rng, total_s - presencia_s, n_seg + 1, 0.0)
        segmentos, t = [], 0.0
        for d, h in zip(duraciones, huecos):
            t += h
            segmentos.append((t, d))
            t += d
        return segmentos

    # Muestreo ponderado de inicios por la energía del arco
    tension = fila_idx / 15.0
    rejilla = [total_s * k / 600 for k in range(600)]
    pesos = [(0.35 + 0.65 * forma.E(t)) if tension < 0.4 else forma.E(t) ** (0.5 + 3 * tension)
             for t in rejilla]
    inicios = sorted(rng.choices(rejilla, weights=pesos, k=n_seg))
    # Resolver solapes empujando hacia delante, luego comprimir si desborda
    segs, fin_prev = [], -1e9
    for ini, d in zip(inicios, duraciones):
        ini = max(ini, fin_prev + 2.0)
        segs.append([ini, d])
        fin_prev = ini + d
    exceso = fin_prev - total_s
    if exceso > 0:
        huecos = [segs[0][0]] + [segs[k][0] - (segs[k - 1][0] + segs[k - 1][1]) for k in range(1, len(segs))]
        total_huecos = sum(huecos)
        factor = max(0.0, (total_huecos - exceso) / total_huecos) if total_huecos > 0 else 0.0
        t = 0.0
        for k, (h, s) in enumerate(zip(huecos, segs)):
            t += h * factor
            s[0] = t
            t += s[1]
    return [(s[0], s[1]) for s in segs]


# ----------------------------------------------------------------------------
# Construcción de la pista
# ----------------------------------------------------------------------------
class Pista:
    def __init__(self, canal, nota, velocity, nombre, programa, detune_cents, forma, capas, intensidad, rng, instrumento=None, estilo="drone", destino="general"):
        self.canal, self.nota, self.vel = canal, nota, velocity
        self.forma, self.capas, self.k, self.rng = forma, capas, intensidad, rng
        self.estilo, self.destino = estilo, destino
        self.detune_bend = int(round(detune_cents / 200.0 * 8192))
        self.ev = []  # (tick, orden, Message)
        self.ultimo_cc = {}
        nombre = nombre.encode("latin-1", "replace").decode("latin-1")
        self.add(0, 0, MetaMessage("track_name", name=nombre))
        if instrumento:
            self.add(0, 0, MetaMessage("instrument_name", name=instrumento))
        self.add(0, 1, Message("program_change", channel=canal, program=programa))
        self.cc(0, 7, 110)
        self.cc(0, 11, 127)
        self.bend(0, self.detune_bend)

    def add(self, t_s, orden, msg):
        self.ev.append((seg_a_ticks(t_s), orden, msg))

    def cc(self, t_s, num, val):
        val = clamp(val)
        if self.ultimo_cc.get(num) != val:  # no repetir valores iguales
            self.ultimo_cc[num] = val
            self.add(t_s, 3, Message("control_change", channel=self.canal, control=num, value=val))

    def bend(self, t_s, val):
        self.add(t_s, 3, Message("pitchwheel", channel=self.canal, pitch=max(-8192, min(8191, int(val)))))

    def aftertouch(self, t_s, val):
        self.add(t_s, 3, Message("aftertouch", channel=self.canal, value=clamp(val)))

    def note_on(self, t_s, vel, nota=None):
        self.add(t_s, 2, Message("note_on", channel=self.canal, note=self.nota if nota is None else nota,
                                 velocity=clamp(vel, 1, 127)))

    def note_off(self, t_s, nota=None):
        self.add(t_s, 4, Message("note_off", channel=self.canal, note=self.nota if nota is None else nota, velocity=0))

    # ---- envolvente de expresión (siempre fluida) ------------------------
    def envolvente(self, ini, dur, rampa_s):
        suelo = 24
        rampa = min(rampa_s, dur / 2.0) if rampa_s > 0 else 0.0
        E = self.forma.E
        arco = "arco" in self.capas

        def expr(t):
            v = 1.0
            if rampa > 0:
                if t - ini < rampa:
                    v = ((t - ini) / rampa) ** 1.5
                elif ini + dur - t < rampa:
                    v = ((ini + dur - t) / rampa) ** 1.5
            techo = (0.5 + 0.5 * E(t)) if arco else 1.0
            return suelo + (127 - suelo) * v * techo

        paso = 0.5 if rampa > 0 else 2.0
        t = ini
        while t < ini + dur:
            self.cc(t, 11, expr(t))
            t += paso
        self.cc(ini + dur, 11, expr(ini + dur))

    # ---- capa mod ---------------------------------------------------------
    def modulacion(self, ini, dur):
        rng, k, E = self.rng, self.k, self.forma.E
        # Glissando de llegada desde abajo
        gl = min(rng.uniform(3, 10), dur / 3)
        prof = -8192 * rng.uniform(0.4, 1.0) * k  # hasta -2 semitonos
        pasos = 24
        for i in range(pasos + 1):
            x = i / pasos
            self.bend(ini + gl * x, self.detune_bend + prof * (1 - x) ** 2)
        # CC1 (mod/FM), CC74 (filtro), aftertouch
        wobble_f = rng.uniform(0.15, 0.4)
        t = ini + gl
        while t < ini + dur:
            prog = (t - ini) / dur
            e = E(t)
            mod = 127 * k * e * prog ** 2
            if e > 0.85:  # se desboca en el clímax
                mod += 30 * math.sin(2 * math.pi * wobble_f * t)
            self.cc(t, 1, mod)
            filtro = 30 + 97 * k * e * (0.4 + 0.6 * prog)
            self.cc(t, 74, filtro)
            self.aftertouch(t, 127 * k * e * prog)
            if e > 0.7:  # vibrato de altura que crece con el clímax
                self.bend(t, self.detune_bend + 500 * k * (e - 0.7) / 0.3 * math.sin(2 * math.pi * 0.25 * t))
            t += 1.0
        self.bend(ini + dur, self.detune_bend)
        self.cc(ini + dur, 1, 0)
        self.cc(ini + dur, 74, 64)
        self.aftertouch(ini + dur, 0)

    # ---- segmento completo -------------------------------------------------
    def segmento(self, ini, dur, rampa_s):
        if self.estilo == "doom":
            self.golpes(ini, dur, self.nota, self.vel)
            return
        self.envolvente(ini, dur, rampa_s)
        self.note_on(ini, self.vel)
        self.note_off(ini + dur)
        if "mod" in self.capas:
            self.modulacion(ini, dur)

    # ---- estilo doom: golpes de acorde reatacados, crescendos, dive bombs ----
    def golpes(self, ini, dur, nota, vel):
        """Divide un segmento en golpes largos (12-50 s) separados por un respiro
        corto; cada golpe ataca fuerte, crece (crescendo de ampli), deja entrar el
        feedback y, a veces, cae medio tono o un tono al final (dive)."""
        rng, k, E = self.rng, self.k, self.forma.E
        t, fin = ini, ini + dur
        while fin - t > 4.0:
            e = E(t)
            L = min(fin - t, rng.uniform(12, 50) * (1.3 - 0.5 * e))   # en el clímax, golpes más seguidos
            gap = rng.uniform(0.4, 1.6)
            if fin - (t + L) < 4.0:
                L = fin - t
                gap = 0.0
            acento = vel if rng.random() < 0.7 else int(vel * 0.8)
            self.note_on(t, acento, nota)
            self.note_off(t + L, nota)
            # expresión: ataque casi inmediato, valle, crescendo largo hasta el final, corte
            suelo = 60
            pasos = max(6, int(L / 1.5))
            for j in range(pasos + 1):
                x = j / pasos
                if x < 0.08:
                    v = 127
                elif x < 0.25:
                    v = 127 - (127 - suelo) * (x - 0.08) / 0.17
                else:
                    v = suelo + (127 - suelo) * ((x - 0.25) / 0.75) ** 1.6
                self.cc(t + L * x, 11, v)
            # drive / feedback (CC74): salto al golpear, luego trepa con la energía
            self.cc(t, 74, 70 + 40 * k * e)
            self.cc(t + L * 0.6, 74, 90 + 37 * k * e)
            self.cc(t + L, 74, 127 if e > 0.6 else 100)
            # feedback / mod (CC1): entra en la segunda mitad del golpe
            self.cc(t, 1, 10)
            self.cc(t + L * 0.5, 1, 30 + 60 * k * e)
            self.cc(t + L, 1, 60 + 67 * k * e)
            # presión: pulso lento (respiración del ampli)
            for j in range(0, int(L), 2):
                self.aftertouch(t + j, 64 + 60 * k * math.sin(j / L * math.pi) * e)
            # dive bomb al final, con más probabilidad cuanto más energía
            if rng.random() < 0.25 + 0.5 * e * k:
                prof = -8192 * rng.choice([0.25, 0.5, 1.0]) * k     # 0.5 / 1 / 2 semitonos
                dive = min(6.0, L * 0.3)
                for j in range(13):
                    x = j / 12
                    self.bend(t + L - dive + dive * x, self.detune_bend + prof * x ** 2)
                self.bend(t + L + 0.05, self.detune_bend)
            t += L + gap
        self.aftertouch(fin, 0)
        self.cc(fin, 1, 0)

    def voces(self, palabras, rampa_s):
        """Varias palabras en la misma pista (modo 8 pistas): cada una conserva
        su nota y sus segmentos; la expresión y la modulación se calculan sobre
        la actividad conjunta (unión de intervalos) porque el canal es común."""
        if self.estilo == "doom":
            for nota, vel, segmentos in palabras:
                for ini, dur in segmentos:
                    self.golpes(ini, dur, nota, vel)
            return
        for nota, vel, segmentos in palabras:
            for ini, dur in segmentos:
                self.note_on(ini, vel, nota)
                self.note_off(ini + dur, nota)
        intervalos = sorted((ini, ini + dur) for _, _, segs in palabras for ini, dur in segs)
        union = []
        for a, b in intervalos:
            if union and a <= union[-1][1] + 0.01:
                union[-1][1] = max(union[-1][1], b)
            else:
                union.append([a, b])
        for a, b in union:
            self.envolvente(a, b - a, rampa_s)
            if "mod" in self.capas:
                self.modulacion(a, b - a)

    # ---- destino "ableton": pliega CC11 en presión y velocity ---------------
    def plegar_ableton(self):
        """Los instrumentos nativos de Live (Analog, Wavetable...) y Expression
        Control no leen CC11 ni CC74 como fuentes fijas; sí leen Modwheel (CC1),
        Pressure (aftertouch), Slide y pitch bend. Aquí la curva de expresión
        (fades, crescendos de ampli) se funde con la presión en un solo carril de
        aftertouch y escala la velocity de cada nota, de modo que mapeando
        Press → Volume/Rising Wind en la plantilla no se pierde la dinámica.
        CC11 y CC74 se conservan por si otro sinte los usa."""
        DESFASE = seg_a_ticks(0.3)             # la primera nota no cae en el tick 0 (evita el clic de arranque)
        self.ev = [(t + DESFASE if msg.type in ("note_on", "note_off", "aftertouch", "pitchwheel")
                    or (msg.type == "control_change" and msg.control in (1, 11, 74)) else t, o, msg)
                   for t, o, msg in self.ev]
        self.ev.sort(key=lambda e: (e[0], e[1]))
        # 1) carril combinado de presión = expresión x respiración; velocity según expresión
        otros, curva, expr, pres = [], [], 127, 0
        for t, orden, msg in self.ev:
            if msg.type == "control_change" and msg.control == 11:
                expr = msg.value
                curva.append((t, clamp(expr * (0.55 + 0.45 * pres / 127))))
            elif msg.type == "aftertouch":
                pres = msg.value
                curva.append((t, clamp(expr * (0.55 + 0.45 * pres / 127))))
                continue
            elif msg.type == "note_on":
                msg = msg.copy(velocity=clamp(msg.velocity * (0.45 + 0.55 * expr / 127), 1, 127))
            otros.append((t, orden, msg))
        # 2) ataque suave: cuando una nota arranca con la pista en silencio, la presión
        #    entra en rampa de 150 ms (60 % -> 100 %) en vez de saltar (clic)
        RAMPA = [(0.0, 0.6), (0.05, 0.75), (0.1, 0.9), (0.15, 1.0)]
        L = seg_a_ticks(0.15)
        sonando, inicios = 0, []
        for t, orden, msg in otros:
            if msg.type == "note_on":
                if sonando == 0:
                    inicios.append(t)
                sonando += 1
            elif msg.type == "note_off":
                sonando = max(0, sonando - 1)
        curva.sort()
        for t0 in inicios:
            objetivo = next((v for t, v in reversed(curva) if t <= t0 + L), 64)
            curva = [(t, v) for t, v in curva if not (t0 <= t < t0 + L + 1)]
            curva += [(t0 + seg_a_ticks(d), clamp(objetivo * f)) for d, f in RAMPA]
        curva.sort()
        ultimo = None
        for t, v in curva:
            if v != ultimo:
                otros.append((t, 1 if any(t == t0 for t0 in inicios) else 3,
                              Message("aftertouch", channel=self.canal, value=v)))
                ultimo = v
        self.ev = otros

    def cerrar(self, total_s):
        if self.destino == "ableton":
            self.plegar_ableton()
        fin = max([seg_a_ticks(total_s)] + [t for t, _, _ in self.ev])
        self.ev.append((fin, 9, MetaMessage("end_of_track")))
        self.ev.sort(key=lambda e: (e[0], e[1]))
        pista = MidiTrack()
        t_prev = 0
        for t, _, msg in self.ev:
            msg.time = t - t_prev
            pista.append(msg)
            t_prev = t
        return pista


def componer(filas, *, minutos=30.0, modo="max", capas=("arco", "mod"), intensidad=0.8, tonica=50,
             semilla=1, rampa=20.0, programa=None, detune=0.0, sinte_a="lyra", sinte_b="terra", corte=8,
             sin_canal_10=False, pistas=16, estilo="drone", destino="general"):
    """Compone la obra a partir de [(palabra, contador), ...].
    sinte_a suena en las `corte` primeras filas (las palabras más frecuentes) y
    sinte_b en el resto; corte=16 pone el mismo sinte en toda la obra.
    pistas=8 agrupa las filas de dos en dos (1+2, 3+4, ...) en 8 pistas/canales,
    para DAWs limitados como Ableton Live Lite: cada palabra conserva su nota y
    su presencia, pero la pareja comparte canal y por tanto la modulación.
    `programa` fuerza un instrumento GM para todas las pistas (None = el del sinte).
    destino="ableton": pliega la expresión (CC11) en aftertouch y velocity, que es
    lo que leen Expression Control y los sintes nativos de Live sin mapear nada.
    Devuelve (MidiFile, tabla) donde tabla es una lista de dicts por canal."""
    if sinte_a not in SINTES or sinte_b not in SINTES:
        raise ValueError(f"Sinte desconocido; opciones: {', '.join(SINTES)}")
    capas = set(capas)
    desconocidas = capas - {"arco", "mod"}
    if desconocidas:
        raise ValueError(f"Capas desconocidas: {', '.join(desconocidas)}")
    k = max(0.0, min(1.0, intensidad))
    filas = sorted([(w, int(c)) for w, c in filas if int(c) > 0], key=lambda f: (-f[1], f[0]))
    if not filas:
        raise ValueError("No hay palabras con contador > 0.")

    total_s = minutos * 60.0
    rng = random.Random(semilla)
    forma = Forma(total_s, "arco" in capas)
    canales = [c for c in range(16) if not (sin_canal_10 and c == 9)]
    filas = filas[:len(canales)]
    ref = max(c for _, c in filas) if modo == "max" else sum(c for _, c in filas)

    mid = MidiFile(type=1, ticks_per_beat=TICKS_POR_NEGRA)
    meta = MidiTrack()
    meta.append(MetaMessage("track_name", name="Dialogo - drone", time=0))
    meta.append(MetaMessage("set_tempo", tempo=mido.bpm2tempo(BPM), time=0))
    meta.append(MetaMessage("time_signature", numerator=4, denominator=4, time=0))
    meta.append(MetaMessage("end_of_track", time=seg_a_ticks(total_s)))
    mid.tracks.append(meta)

    tabla = []
    por_fila = []  # (i, palabra, cont, nota, vel, segmentos, det, rol)
    for i, (palabra, cont) in enumerate(filas):
        rol, intervalo, vel = (PALETA_DOOM if estilo == "doom" else PALETA)[i]
        nota = max(0, min(127, tonica + intervalo))
        fraccion = cont / ref
        presencia = fraccion * total_s
        n_seg = max(1, int(round(2 + 10 * fraccion)))
        if estilo == "doom":
            n_seg = max(1, int(round(1 + 5 * fraccion)))   # bloques más largos: el golpe los trocea
        if "arco" in capas and i >= 10:
            n_seg = max(1, n_seg - 1)  # las tensiones aparecen en bloques más largos
        segmentos = repartir_segmentos(rng, forma, i, total_s, presencia, n_seg)
        det = rng.uniform(-detune, detune) if detune else 0.0
        por_fila.append((i, palabra, cont, nota, vel, segmentos, det, rol, presencia))

    por_pista = 2 if pistas == 8 else 1
    grupos = [por_fila[j:j + por_pista] for j in range(0, len(por_fila), por_pista)]
    for g, (grupo, canal) in enumerate(zip(grupos, canales)):
        i0 = grupo[0][0]
        letra = "A" if i0 < corte else "B"
        sinte = SINTES[sinte_a if letra == "A" else sinte_b]
        prog = programa if programa is not None else sinte["programa"]
        etiqueta = sinte["nombre"]
        nombre = f"[{etiqueta}] " + " + ".join(f"{f[1]} ({f[2]})" for f in grupo)
        det_pista = grupo[0][6]
        mapeo = sinte["mapeo"]
        if destino == "ableton":
            mapeo = "ABLETON | Expression Control: Mod=CC1 Press=expresion+respiracion Slide=CC74 | PB range 2 st"
            nombre = f"{g + 1:02d} " + " + ".join(f"{f[1]} ({f[2]})" for f in grupo)
        pista = Pista(canal, grupo[0][3], grupo[0][4], nombre, prog, det_pista, forma, capas, k, rng, mapeo, estilo, destino)
        if len(grupo) == 1:
            _, palabra, cont, nota, vel, segmentos, det, rol, presencia = grupo[0]
            for ini, dur in segmentos:
                pista.segmento(ini, dur, rampa)
        else:
            pista.voces([(f[3], f[4], f[5]) for f in grupo], rampa)
        mid.tracks.append(pista.cerrar(total_s))
        for (i, palabra, cont, nota, vel, segmentos, det, rol, presencia) in grupo:
            tabla.append({"canal": canal + 1, "palabra": palabra, "contador": cont, "presencia_min": presencia / 60,
                          "nota": nota, "altura": nombre_nota(nota, det_pista), "segmentos": len(segmentos),
                          "sinte": etiqueta, "grupo": letra, "rol": rol, "detune": det_pista, "fila": i + 1})
    return mid, tabla


def separar(mid, tabla):
    """Divide la obra en un fichero MIDI (tipo 1) por pista, con el mismo tempo,
    numerados por orden de pista: 01_nada+siempre.mid, 02_... Al soltarlos todos
    a la vez en la primera pista del Arrangement de Ableton, Live los reparte en
    pistas consecutivas ya existentes (las de tu plantilla), en vez de crear
    pistas nuevas sin instrumento. Devuelve [(nombre_fichero, MidiFile), ...]."""
    meta = mid.tracks[0]
    por_canal = {}
    for f in tabla:
        por_canal.setdefault(f["canal"], []).append(f["palabra"])
    salida = []
    for i, pista in enumerate(mid.tracks[1:], start=1):
        canal = next((m.channel for m in pista if hasattr(m, "channel")), i - 1) + 1
        palabras = "+".join(por_canal.get(canal, [f"pista{i}"]))
        palabras = re.sub(r"[^\w+-]+", "_", palabras)
        uno = MidiFile(type=1, ticks_per_beat=mid.ticks_per_beat)
        uno.tracks.append(MidiTrack([m.copy() for m in meta]))
        uno.tracks.append(MidiTrack([m.copy() for m in pista]))
        salida.append((f"{i:02d}_{palabras}.mid", uno))
    return salida


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("frecuencias", type=Path)
    p.add_argument("-o", "--salida", type=Path, default=Path("obra.mid"))
    p.add_argument("--minutos", type=float, default=30.0)
    p.add_argument("--modo", choices=["max", "sum"], default="max",
                   help="max: la palabra más frecuente suena toda la obra (drone). sum: reparto literal")
    p.add_argument("--capas", default="arco,mod",
                   help="capas de intensidad separadas por comas: arco,mod (por defecto ambas) o 'ninguna' = drone puro")
    p.add_argument("--intensidad", type=float, default=0.8, help="0..1: cuánto muerden las capas")
    p.add_argument("--tonica", type=int, default=50, help="nota MIDI de la fundamental (50 = D3; 38 = D2 es más subterráneo, muchos sintes no llegan)")
    p.add_argument("--semilla", type=int, default=1, help="semilla aleatoria: misma semilla, misma obra")
    p.add_argument("--rampa", type=float, default=20.0, help="segundos de fade-in/out de cada segmento (0 = sin fades)")
    p.add_argument("--programa", type=int, default=None,
                   help="fuerza un instrumento General MIDI (0-127) en todas las pistas; por defecto el de cada sinte")
    p.add_argument("--detune", type=float, default=0.0, help="desafinación máxima por canal en cents (pitch bend)")
    p.add_argument("--sinte-a", choices=list(SINTES), default="lyra", help="sinte de las palabras frecuentes (filas 1..corte)")
    p.add_argument("--sinte-b", choices=list(SINTES), default="terra", help="sinte de las palabras raras (filas corte+1..16)")
    p.add_argument("--corte", type=int, default=8, help="cuántas filas van al sinte A (16 = todo al sinte A)")
    p.add_argument("--sin-canal-10", action="store_true", help="salta el canal 10 (percusión GM); usa 15 filas")
    p.add_argument("--estilo", choices=["drone", "doom"], default="doom",
                   help="doom: golpes de acorde reatacados, crescendos, feedback y dive bombs (Sunn O))) )")
    p.add_argument("--pistas", type=int, choices=[16, 8], default=16,
                   help="8 = agrupa las filas de dos en dos en 8 pistas (Ableton Live Lite)")
    p.add_argument("--separar", action="store_true",
                   help="además del fichero completo, escribe un .mid por pista en una carpeta <salida>_pistas/ (plantilla de Ableton)")
    p.add_argument("--destino", choices=["general", "ableton"], default="general",
                   help="ableton: la dinámica (CC11) va plegada en aftertouch y velocity para Expression Control / sintes nativos de Live")
    args = p.parse_args()

    capas = () if args.capas.strip() == "ninguna" else tuple(c.strip() for c in args.capas.split(",") if c.strip())
    filas = leer_frecuencias(args.frecuencias)
    if not filas:
        raise SystemExit("El fichero de frecuencias no tiene filas con contador > 0.")
    try:
        mid, tabla = componer(filas, minutos=args.minutos, modo=args.modo, capas=capas, intensidad=args.intensidad,
                              tonica=args.tonica, semilla=args.semilla, rampa=args.rampa, programa=args.programa,
                              detune=args.detune, sinte_a=args.sinte_a, sinte_b=args.sinte_b, corte=args.corte,
                              sin_canal_10=args.sin_canal_10, pistas=args.pistas, estilo=args.estilo,
                              destino=args.destino)
    except ValueError as e:
        raise SystemExit(str(e))

    print(f"capas: {', '.join(sorted(capas)) or 'ninguna (drone puro)'}  ·  intensidad {args.intensidad:.2f}")
    print(f"{'canal':>5}  {'palabra':<22} {'cont':>5}  {'presencia':>9}  nota  {'altura / Hz':<16} {'seg':>3}  {'sinte':<7} rol")
    for f in tabla:
        print(f"{f['canal']:>5}  {f['palabra']:<22} {f['contador']:>5}  {f['presencia_min']:>7.1f} min  {f['nota']:>4}  "
              f"{f['altura']:<16} {f['segmentos']:>3}  {f['sinte']:<7} {f['rol']}"
              + (f"  [{f['detune']:+.1f}c]" if f['detune'] else ""))

    mid.save(str(args.salida))
    n_ev = sum(len(t) for t in mid.tracks)
    print(f"\nMIDI guardado en {args.salida}  ·  {mid.length / 60:.2f} min  ·  {len(mid.tracks) - 1} canales  ·  {n_ev} eventos")
    if args.separar:
        carpeta = args.salida.with_name(args.salida.stem + "_pistas")
        carpeta.mkdir(exist_ok=True)
        for nombre, uno in separar(mid, tabla):
            uno.save(str(carpeta / nombre))
        print(f"{len(mid.tracks) - 1} ficheros de una pista en {carpeta}/ (selecciónalos todos y suéltalos en la pista 1 de Ableton)")


if __name__ == "__main__":
    main()
