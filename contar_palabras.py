#!/usr/bin/env python3
"""
Paso 2 — Cuenta, en la transcripción del diálogo, las palabras definidas en un
diccionario y escribe un fichero de texto plano con el formato:

    <palabra>: <contador>

ordenado de mayor a menor frecuencia (a igual frecuencia, orden alfabético).

Uso:
    python contar_palabras.py dialogo.txt diccionario.txt -o frecuencias.txt
    python contar_palabras.py dialogo.txt diccionario.txt --incluir-ceros   # lista también las palabras ausentes
    python contar_palabras.py dialogo.txt diccionario.txt --sin-acentos     # "corazón" cuenta como "corazon"

El diccionario es un fichero con una entrada por línea (se ignoran líneas
vacías y las que empiezan por #). Se aceptan expresiones de varias palabras
("no sé", "a veces"): se buscan como secuencia. Varias formas separadas por
comas cuentan como una sola entrada, con el nombre de la primera:

    cos, cossos, cuerpo, cuerpos
    tecnologia, tecnología, tecnologies, tecnologías
"""
import argparse
import re
import unicodedata
from collections import Counter
from pathlib import Path

TOKEN_RE = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", re.UNICODE)


def normalizar(texto: str, sin_acentos: bool) -> str:
    texto = unicodedata.normalize("NFC", texto).casefold()
    if sin_acentos:
        texto = "".join(c for c in unicodedata.normalize("NFD", texto)
                        if unicodedata.category(c) != "Mn")
    return texto


def tokenizar(texto: str, sin_acentos: bool):
    return TOKEN_RE.findall(normalizar(texto, sin_acentos))


def cargar_diccionario(ruta: Path, sin_acentos: bool):
    """Devuelve [(nombre, [variantes como tuplas de tokens]), ...]."""
    return parsear_diccionario(ruta.read_text(encoding="utf-8"), sin_acentos)


def parsear_diccionario(texto: str, sin_acentos: bool):
    entradas, vistas = [], set()
    for linea in texto.splitlines():
        linea = linea.split("#", 1)[0].strip()
        if not linea:
            continue
        formas = [f.strip() for f in linea.split(",") if f.strip()]
        nombre = formas[0]
        variantes = []
        for f in formas:
            toks = tuple(tokenizar(f, sin_acentos))
            if toks and toks not in vistas:
                vistas.add(toks)
                variantes.append(toks)
        if variantes:
            entradas.append((nombre, variantes))
    return entradas


def nombres(entradas):
    return [n for n, _ in entradas]


def ultima(tokens, entradas, ventana=60, aprox=False):
    """Nombre de la última entrada del diccionario que aparece en los tokens (o None)."""
    a_nombre = {v: nombre for nombre, vs in entradas for v in vs}
    max_len = max((len(v) for v in a_nombre), default=1)
    simples = _indice_aprox(entradas) if aprox else []
    n = len(tokens)
    for i in range(n - 1, max(-1, n - ventana - 1), -1):
        for L in range(1, max_len + 1):
            cand = tuple(tokens[i:i + L])
            if cand in a_nombre:
                return a_nombre[cand]
        for nombre, forma in simples:
            if _parecido(tokens[i], forma):
                return nombre
    return None


def _plano(t: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", t) if unicodedata.category(ch) != "Mn")


SUFIJOS_PLURAL = {"s", "es", "os", "sos", "ses", "ns"}        # plural (es/ca)
SUFIJOS_GENERO = {"a", "o", "as"}                              # género, solo en formas de 5+ letras


def _parecido(token: str, forma: str) -> bool:
    """Coincidencia aproximada entre una palabra oída y una forma del diccionario:
    - tildes y mayúsculas indiferentes;
    - plural y género: "arte" cuenta "artes", "cos" cuenta "cossos" (no "costa");
    - una letra de diferencia (error de transcripción) solo en formas de 6+ letras.
    "arte" NO cuenta "parte" (el principio debe coincidir)."""
    t, f = _plano(token), _plano(forma)
    if t == f:
        return True
    if len(f) >= 3 and t.startswith(f):
        suf = t[len(f):]
        if suf in SUFIJOS_PLURAL or (len(f) >= 5 and suf in SUFIJOS_GENERO):
            return True
    if len(f) >= 6 and abs(len(t) - len(f)) <= 1 and t[:2] == f[:2]:
        # distancia de edición <= 1
        if len(t) == len(f):
            return sum(a != b for a, b in zip(t, f)) <= 1
        corto, largo = (t, f) if len(t) < len(f) else (f, t)
        i = 0
        while i < len(corto) and corto[i] == largo[i]:
            i += 1
        return corto[i:] == largo[i + 1:]
    return False


def _indice_aprox(entradas):
    """Formas de una sola palabra, para la búsqueda aproximada."""
    return [(nombre, v[0]) for nombre, vs in entradas for v in vs if len(v) == 1]


def contar(tokens, entradas, aprox=False):
    contador = Counter()
    n = len(tokens)
    a_nombre = {v: nombre for nombre, vs in entradas for v in vs}
    max_len = max((len(v) for v in a_nombre), default=1)
    simples = _indice_aprox(entradas) if aprox else []
    # Para cada posición probamos primero la expresión más larga (greedy)
    i = 0
    while i < n:
        encontrado = False
        for L in range(min(max_len, n - i), 0, -1):
            cand = tuple(tokens[i:i + L])
            if cand in a_nombre:
                contador[a_nombre[cand]] += 1
                i += L
                encontrado = True
                break
        if not encontrado and simples:
            for nombre, forma in simples:
                if _parecido(tokens[i], forma):
                    contador[nombre] += 1
                    break
        if not encontrado:
            i += 1
    return contador


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("transcripcion", type=Path)
    p.add_argument("diccionario", type=Path)
    p.add_argument("-o", "--salida", type=Path, default=Path("frecuencias.txt"))
    p.add_argument("--incluir-ceros", action="store_true")
    p.add_argument("--sin-acentos", action="store_true")
    p.add_argument("--exacto", action="store_true", help="desactiva la coincidencia aproximada (plurales, tildes, 1 letra)")
    args = p.parse_args()

    entradas = cargar_diccionario(args.diccionario, args.sin_acentos)
    tokens = tokenizar(args.transcripcion.read_text(encoding="utf-8"), args.sin_acentos)
    contador = contar(tokens, entradas, aprox=not args.exacto)

    filas = [(nombre, contador.get(nombre, 0)) for nombre in nombres(entradas)]
    if not args.incluir_ceros:
        filas = [f for f in filas if f[1] > 0]
    filas.sort(key=lambda f: (-f[1], f[0]))

    args.salida.write_text("".join(f"{w}: {c}\n" for w, c in filas), encoding="utf-8")
    print(f"{len(tokens)} palabras en el diálogo · {len(filas)} entradas escritas en {args.salida}")
    for w, c in filas[:16]:
        print(f"  {w}: {c}")


if __name__ == "__main__":
    main()
