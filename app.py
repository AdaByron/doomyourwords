#!/usr/bin/env python3
"""
Interfaz web local: audio (archivo o micrófono) → transcripción Whisper →
contador de palabras en tiempo real → descarga del MIDI de la obra.

    pip install -r requirements.txt
    python app.py                 # abre http://127.0.0.1:8765 en el navegador
    python app.py --modelo medium --puerto 9000

Todo corre en tu Mac; el audio no sale de tu máquina.
"""
import argparse
import io
import zipfile
import json
import re
import tempfile
import threading
import time
import webbrowser
from collections import Counter
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse

import contar_palabras as cp
import generar_midi as gm

AQUI = Path(__file__).resolve().parent
app = FastAPI(title="Diálogo → drone")

# ----------------------------------------------------------------------------
# Estado global (aplicación de un solo usuario)
# ----------------------------------------------------------------------------
class Estado:
    def __init__(self, modelo: str, idioma: str):
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.version = 0
        self.modelo_nombre = modelo
        self.idioma = idioma
        self.modelo = None
        self.modelo_estado = "sin cargar"
        self.sin_acentos = False
        self.diccionario_texto = (AQUI / "diccionario.txt").read_text(encoding="utf-8")
        self.entradas = cp.cargar_diccionario(AQUI / "diccionario.txt", False)
        self.tokens = []
        self.lineas = []            # [(t_inicio, texto)]
        self.contador = Counter()
        self.fase = "listo"         # listo | transcribiendo | grabando | error
        self.progreso = 0.0
        self.mensaje = ""
        self.duracion_audio = 0.0
        self.cola_chunks = []
        self.worker = None
        # grabación en vivo: audio continuo (16 kHz float32) y punto de confirmación
        self.audio = np.zeros(0, dtype=np.float32)
        self.audio_ini = 0.0   # segundo absoluto al que corresponde audio[0]; lo anterior ya se descartó
        self.t_commit = 0.0
        self.t_pase = 0.0      # duración del último pase de Whisper (s)
        self.idioma_fijado = None   # idioma detectado en la sesión en vivo
        self.aprox = True           # coincidencia aproximada en el diccionario

    # -- notificación a los clientes SSE --
    def tocar(self):
        self.version += 1
        self.cond.notify_all()

    def recontar(self):
        self.contador = cp.contar(self.tokens, self.entradas, aprox=self.aprox)

    def snapshot(self):
        filas = [(n, self.contador.get(n, 0)) for n in cp.nombres(self.entradas)]
        filas.sort(key=lambda f: (-f[1], f[0]))
        return {
            "version": self.version,
            "fase": self.fase,
            "progreso": round(self.progreso, 3),
            "mensaje": self.mensaje,
            "modelo": self.modelo_nombre,
            "modelo_estado": self.modelo_estado,
            "n_tokens": len(self.tokens),
            "frecuencias": [{"palabra": w, "contador": c} for w, c in filas],
            "ultimas_lineas": [t for _, t in self.lineas[-12:]],
            "ultima_palabra": cp.ultima(self.tokens, self.entradas, aprox=self.aprox),
            "idioma": self.idioma_fijado or self.idioma,
            "retraso_s": round(max(0.0, self.audio_ini + len(self.audio) / SR - self.t_commit), 1) if self.fase == "grabando" else 0.0,
            "t_pase": round(self.t_pase, 1),
            "bufer_s": MIN_NUEVO_S,
            "duracion_audio": round(self.duracion_audio, 1),
        }

    def frecuencias_txt(self):
        filas = [(n, c) for n, c in ((n, self.contador.get(n, 0)) for n in cp.nombres(self.entradas)) if c > 0]
        filas.sort(key=lambda f: (-f[1], f[0]))
        return "".join(f"{w}: {c}\n" for w, c in filas)


E: Estado = None  # se crea en main()


def cargar_modelo():
    with E.lock:
        if E.modelo is not None:
            return E.modelo
        E.modelo_estado = "cargando"
        E.tocar()
    from faster_whisper import WhisperModel
    import os
    m = WhisperModel(E.modelo_nombre, device="auto", compute_type="int8", cpu_threads=max(4, os.cpu_count() or 4))
    with E.lock:
        E.modelo = m
        E.modelo_estado = "cargado"
        E.tocar()
    return m


def transcribir_fichero(ruta: Path, t_offset: float, es_chunk: bool):
    """Transcribe un fichero y va añadiendo tokens al estado según llegan segmentos."""
    modelo = cargar_modelo()
    idioma = None if E.idioma in ("auto", "", None) else E.idioma
    segmentos, info = modelo.transcribe(str(ruta), language=idioma, vad_filter=True, beam_size=1)
    with E.lock:
        if not es_chunk:
            E.duracion_audio = info.duration
    for seg in segmentos:
        texto = seg.text.strip()
        with E.lock:
            if texto:
                E.tokens.extend(cp.tokenizar(texto, E.sin_acentos))
                E.lineas.append((t_offset + seg.start, texto))
                E.recontar()
            if not es_chunk and info.duration:
                E.progreso = min(1.0, seg.end / info.duration)
            E.tocar()


def hilo_archivo(ruta: Path):
    try:
        transcribir_fichero(ruta, 0.0, False)
        with E.lock:
            E.fase, E.progreso, E.mensaje = "listo", 1.0, "Transcripción terminada"
            E.tocar()
    except Exception as e:  # noqa
        with E.lock:
            E.fase, E.mensaje = "error", f"Error: {e}"
            E.tocar()
    finally:
        ruta.unlink(missing_ok=True)


SR = 16000
CONTEXTO_S = 3.0     # audio ya confirmado que se repite delante de la ventana para dar contexto
MARGEN_S = 0.8       # las palabras que terminan a menos de este margen del final esperan al siguiente pase
MIN_NUEVO_S = 10.0   # búfer: no transcribir hasta tener esto de audio nuevo (--bufer). Ritmo fijo, sin retraso acumulado


VENTANA_MAX_S = 28.0  # Whisper trabaja en bloques de 30 s: nunca le damos más de uno por pase


def procesar_ventana(final: bool):
    """Transcribe desde (t_commit - contexto) hasta el final del audio (como mucho
    VENTANA_MAX_S) con marcas de tiempo por palabra y confirma las palabras que
    ya están lejos del borde. Devuelve True si queda audio pendiente por procesar
    (el llamador repite el pase)."""
    modelo = cargar_modelo()
    with E.lock:
        total_s = E.audio_ini + len(E.audio) / SR
        if total_s - E.t_commit < (0.3 if final else MIN_NUEVO_S):
            return False
        ini_s = max(E.audio_ini, E.t_commit - CONTEXTO_S)
        fin_s = min(total_s, ini_s + VENTANA_MAX_S)
        parcial = fin_s < total_s                     # íbamos muy por detrás: habrá otro pase
        a, b = int((ini_s - E.audio_ini) * SR), int((fin_s - E.audio_ini) * SR)
        ventana = E.audio[a:b].copy()
        idioma = E.idioma_fijado or (None if E.idioma in ("auto", "", None) else E.idioma)
        t_commit = E.t_commit
    segmentos, info = modelo.transcribe(ventana, language=idioma, vad_filter=True, beam_size=1, best_of=1,
                                        temperature=0.0, compression_ratio_threshold=None, log_prob_threshold=None,
                                        word_timestamps=True, condition_on_previous_text=False)
    limite = fin_s if (final and not parcial) else fin_s - MARGEN_S
    nuevas, fin_ultima = [], t_commit
    for seg in segmentos:
        for w in (seg.words or []):
            wa, wb = ini_s + w.start, ini_s + w.end
            if wb <= t_commit + 0.05:      # ya confirmada en un pase anterior
                continue
            if wb > limite:                # demasiado cerca del borde: esperamos
                break
            nuevas.append(w.word.strip())
            fin_ultima = max(fin_ultima, wb)
    with E.lock:
        if idioma is None and E.idioma_fijado is None and getattr(info, "language_probability", 0) > 0.6 and total_s > 4:
            E.idioma_fijado = info.language
        if nuevas:
            texto = " ".join(nuevas)
            E.tokens.extend(cp.tokenizar(texto, E.sin_acentos))
            E.lineas.append((t_commit, texto))
            E.recontar()
        # aunque no haya palabras (silencio), avanzamos el punto de confirmación
        E.t_commit = max(fin_ultima, limite if not nuevas else fin_ultima)
        # soltamos el audio ya confirmado (menos el contexto): la memoria no crece con la sesión
        corte = E.t_commit - CONTEXTO_S - 0.5
        if corte > E.audio_ini + 10:
            n = int((corte - E.audio_ini) * SR)
            E.audio = E.audio[n:]
            E.audio_ini += n / SR
        E.duracion_audio = total_s
        E.tocar()
    return parcial


def hilo_chunks():
    """Decodifica en orden los trozos que llegan del micrófono, los acumula en
    el audio continuo y lanza pases de transcripción sobre la ventana."""
    from faster_whisper.audio import decode_audio
    while True:
        with E.lock:
            if not E.cola_chunks:
                if E.fase != "grabando":
                    break
                E.cond.wait(timeout=0.5)
                continue
            # vaciamos la cola entera: el coste de un pase de Whisper es casi fijo
            # (siempre rellena 30 s), así que conviene transcribir todo lo pendiente
            # de una vez en lugar de ir trozo a trozo y acumular retraso
            pendientes = [r for r, _ in E.cola_chunks]
            E.cola_chunks.clear()
        trozos = []
        for ruta in pendientes:
            try:
                trozos.append(decode_audio(str(ruta), sampling_rate=SR).astype(np.float32))
            except Exception as e:  # noqa
                with E.lock:
                    E.mensaje = f"Error en un trozo: {e}"
            finally:
                ruta.unlink(missing_ok=True)
        try:
            if trozos:
                with E.lock:
                    E.audio = np.concatenate([E.audio, *trozos])
                    E.duracion_audio = E.audio_ini + len(E.audio) / SR
                    E.tocar()
            t0 = time.time()
            while procesar_ventana(final=False):
                pass
            with E.lock:
                E.t_pase = time.time() - t0
        except Exception as e:  # noqa
            with E.lock:
                E.mensaje = f"Error al transcribir: {e}"
                E.tocar()
    # grabación parada: pase final que confirma todo lo que queda
    try:
        while procesar_ventana(final=True):
            pass
    except Exception as e:  # noqa
        with E.lock:
            E.mensaje = f"Error al cerrar la grabación: {e}"
    with E.lock:
        E.worker = None
        E.mensaje = "Grabación terminada"
        E.tocar()


# ----------------------------------------------------------------------------
# Rutas
# ----------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index():
    return (AQUI / "interfaz" / "index.html").read_text(encoding="utf-8")


@app.get("/api/estado")
def estado():
    with E.lock:
        return E.snapshot()


@app.get("/api/eventos")
def eventos():
    def gen():
        ultima = -1
        while True:
            with E.lock:
                if E.version == ultima:
                    E.cond.wait(timeout=15)
                if E.version != ultima:
                    ultima = E.version
                    datos = json.dumps(E.snapshot(), ensure_ascii=False)
                else:
                    datos = None
            yield f"data: {datos}\n\n" if datos else ": ping\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/diccionario")
async def diccionario(texto: str = Form(...), sin_acentos: bool = Form(False), aprox: bool = Form(True)):
    with E.lock:
        E.diccionario_texto = texto
        E.sin_acentos = sin_acentos
        E.aprox = aprox
        E.entradas = cp.parsear_diccionario(texto, sin_acentos)
        # re-tokenizar por si cambió la normalización de acentos
        E.tokens = cp.tokenizar(" ".join(t for _, t in E.lineas), sin_acentos)
        E.recontar()
        E.tocar()
        return E.snapshot()


@app.get("/api/diccionario")
def diccionario_get():
    with E.lock:
        return {"texto": E.diccionario_texto, "sin_acentos": E.sin_acentos, "aprox": E.aprox}


@app.post("/api/reiniciar")
def reiniciar():
    with E.lock:
        E.tokens, E.lineas, E.contador = [], [], Counter()
        E.fase, E.progreso, E.mensaje, E.duracion_audio = "listo", 0.0, "", 0.0
        E.cola_chunks = []
        E.audio, E.audio_ini, E.t_commit, E.idioma_fijado = np.zeros(0, dtype=np.float32), 0.0, 0.0, None
        E.tocar()
        return E.snapshot()


@app.post("/api/audio")
async def audio(archivo: UploadFile = File(...)):
    with E.lock:
        if E.fase in ("transcribiendo", "grabando"):
            return JSONResponse({"error": "Ya hay una transcripción en marcha"}, status_code=409)
        E.fase, E.progreso, E.mensaje = "transcribiendo", 0.0, f"Transcribiendo {archivo.filename}…"
        E.tocar()
    sufijo = Path(archivo.filename or "audio").suffix or ".bin"
    tmp = tempfile.NamedTemporaryFile(suffix=sufijo, delete=False)
    tmp.write(await archivo.read()); tmp.close()
    threading.Thread(target=hilo_archivo, args=(Path(tmp.name),), daemon=True).start()
    return {"ok": True}


@app.post("/api/grabacion/iniciar")
def grabacion_iniciar():
    with E.lock:
        if E.fase == "transcribiendo":
            return JSONResponse({"error": "Espera a que termine la transcripción"}, status_code=409)
        E.fase, E.mensaje, E.progreso = "grabando", "Grabando… el contador se actualiza cada pocos segundos", 0.0
        E.audio, E.audio_ini, E.t_commit = np.zeros(0, dtype=np.float32), 0.0, 0.0
        if E.worker is None:
            E.worker = threading.Thread(target=hilo_chunks, daemon=True)
            E.worker.start()
        E.tocar()
    threading.Thread(target=cargar_modelo, daemon=True).start()
    return {"ok": True}


@app.post("/api/grabacion/chunk")
async def grabacion_chunk(archivo: UploadFile = File(...), t0: float = Form(0.0)):
    datos = await archivo.read()
    if len(datos) < 1000:
        return {"ok": True, "vacio": True}
    tmp = tempfile.NamedTemporaryFile(suffix=".webm", delete=False)
    tmp.write(datos); tmp.close()
    with E.lock:
        E.cola_chunks.append((Path(tmp.name), t0))
        E.tocar()
    return {"ok": True}


@app.post("/api/grabacion/parar")
def grabacion_parar():
    with E.lock:
        E.fase, E.mensaje = "listo", "Grabación detenida; procesando los últimos trozos…"
        E.tocar()
    return {"ok": True}


def _parametros(p: dict):
    capas = [c for c in ("arco", "mod") if p.get(c, True)]
    return dict(minutos=float(p.get("minutos", 30)), modo=p.get("modo", "max"), capas=capas,
                intensidad=float(p.get("intensidad", 0.8)), tonica=int(p.get("tonica", 50)),
                semilla=int(p.get("semilla", 1)), rampa=float(p.get("rampa", 20)),
                detune=float(p.get("detune", 6)), sinte_a=p.get("sinte_a", "lyra"), sinte_b=p.get("sinte_b", "terra"),
                corte=max(1, min(16, int(p.get("corte", 8)))), sin_canal_10=bool(p.get("sin_canal_10", False)),
                pistas=8 if int(p.get("pistas", 16)) == 8 else 16, estilo=p.get("estilo", "doom"),
                destino="ableton" if p.get("destino", "general") == "ableton" else "general")


@app.post("/api/midi")
async def midi(p: dict):
    with E.lock:
        filas = [(w, c) for w, c in E.contador.items() if c > 0]
    if not filas:
        return JSONResponse({"error": "Todavía no hay palabras contadas"}, status_code=400)
    try:
        mid, tabla = gm.componer(filas, **_parametros(p))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    base = re.sub(r"[^\w-]+", "_", p.get("nombre") or "obra")
    if p.get("separar"):
        # un .mid por pista, en un zip: para soltarlos todos a la vez en la plantilla de Ableton
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for nombre, uno in gm.separar(mid, tabla):
                b = io.BytesIO()
                uno.save(file=b)
                z.writestr(f"{base}_pistas/{nombre}", b.getvalue())
            b = io.BytesIO()
            mid.save(file=b)
            z.writestr(f"{base}_pistas/{base}_completa.mid", b.getvalue())
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{base}_pistas.zip"',
                                 "X-Tabla": json.dumps(tabla, ensure_ascii=True)})
    buf = io.BytesIO()
    mid.save(file=buf)
    nombre = base + ".mid"
    return Response(buf.getvalue(), media_type="audio/midi",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"',
                             "X-Tabla": json.dumps(tabla, ensure_ascii=True)})


@app.post("/api/tabla")
async def tabla(p: dict):
    """Solo la asignación canal/nota/sinte, sin generar el MIDI (para la vista previa)."""
    with E.lock:
        filas = [(w, c) for w, c in E.contador.items() if c > 0]
    if not filas:
        return []
    pars = _parametros(p)
    pars["minutos"] = 1.0  # rápido: solo nos interesa la tabla
    _, tabla = gm.componer(filas, **pars)
    return tabla


@app.get("/api/sintes")
def sintes():
    return [{"id": k, "nombre": v["nombre"], "mapeo": v["mapeo"]} for k, v in gm.SINTES.items()]


@app.get("/api/frecuencias.txt")
def frecuencias_txt():
    with E.lock:
        return Response(E.frecuencias_txt(), media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="frecuencias.txt"'})


@app.get("/api/transcripcion.txt")
def transcripcion_txt():
    with E.lock:
        texto = "\n".join(f"[{t:7.1f}s] {l}" for t, l in E.lineas) + "\n"
    return Response(texto, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="transcripcion.txt"'})


def main():
    global E, MIN_NUEVO_S
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--modelo", default="base", help="tiny | base (por defecto: el más rápido que entiende bien) | small | medium | large-v3")
    p.add_argument("--idioma", default="es", help="es, ca, en… o 'auto' para detectar (útil en charlas bilingües)")
    p.add_argument("--puerto", type=int, default=8765)
    p.add_argument("--bufer", type=float, default=10.0,
                   help="segundos de audio que se acumulan antes de cada pase de Whisper (10 por defecto): el contador avanza a ritmo fijo")
    p.add_argument("--sin-navegador", action="store_true")
    args = p.parse_args()
    MIN_NUEVO_S = max(1.0, args.bufer)
    E = Estado(args.modelo, args.idioma)
    threading.Thread(target=cargar_modelo, daemon=True).start()  # precarga
    url = f"http://127.0.0.1:{args.puerto}"
    if not args.sin_navegador:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print(f"\n  Diálogo → drone  ·  {url}\n")
    uvicorn.run(app, host="127.0.0.1", port=args.puerto, log_level="warning")


if __name__ == "__main__":
    main()
