#!/usr/bin/env python3
"""Auditoría de remisiones y casos para la legislación previsional de México.

Subcomandos:
  descargar   baja los textos oficiales de fuentes.json y registra URL, fecha y SHA-256.
  remisiones  extrae las remisiones «artículo N de la Ley X» y comprueba que el destino exista.
  casos       muestra, para cada caso de casos.json, qué leyes aplican y qué tensiones tiene,
              y comprueba contra el corpus que cada artículo citado exista.
"""
import argparse
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.request
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORPUS = HERE / 'corpus'
FUENTES = HERE / 'fuentes.json'
CASOS = HERE / 'casos.json'
UA = 'auditoria-previsional-mx/1.0 (revision de textos legales publicos)'

ORDINALES = r'Bis|Ter|Qu[aá]ter|Quinquies|Sexies|Septies|Octies|Nonies|Decies'
# En México los artículos añadidos llevan letra («15 A», «251-A») o sufijo latino («3o. Bis»).
HEADING = re.compile(
    rf'^\s*ART[IÍ]CULO\s+(?P<n>\d{{1,4}})\s*(?:[º°o]\b\.?)?'
    rf'(?:[\s-]*(?P<s>{ORDINALES}|[A-Z](?![a-záéíóú])))?\s*[.\-–—:]', re.I | re.M)
LABEL = rf'\d{{1,4}}(?:\s*[º°o])?(?:[\s-]*(?:{ORDINALES}|[A-Z]))?'
# «artículo 12, fracción I, de la Ley X»; «artículos 5 A, 6 y 7 de esta Ley».
REF = re.compile(
    rf'\bart[ií]culos?\s+(?P<lista>{LABEL}(?:\s*(?:,|y|e|o)\s*{LABEL})*)'
    r'(?:\s*,?\s*(?:(?:fracci[oó]n|fracciones|inciso|incisos|p[aá]rrafo|apartado)\s+[^,;.]{1,40}?)(?:\s*,\s*(?:fracci[oó]n|inciso|p[aá]rrafo|apartado)\s+[^,;.]{1,40}?)*)?'
    r'\s*,?\s+(?:de|del)\s+(?P<destino>(?:esta|la\s+presente)\s+ley|[^,.;()]{3,120})', re.I)


def norm(s):
    s = unicodedata.normalize('NFKD', s)
    return re.sub(r'\s+', ' ', ''.join(c for c in s if not unicodedata.combining(c))).strip().lower()


def etiqueta(texto):
    """Normaliza «15-A», «15 a», «3o. Bis» a «15 A» o «3 BIS»."""
    t = re.sub(r'(?<=\d)\s*[º°o]\b\.?', '', texto.strip()).replace('-', ' ')
    return re.sub(r'\s+', ' ', t).upper().strip()


def cargar_fuentes():
    return json.loads(FUENTES.read_text(encoding='utf-8'))


def texto_pdf(ruta):
    if shutil.which('pdftotext'):
        return subprocess.run(['pdftotext', str(ruta), '-'], check=True, capture_output=True).stdout.decode('utf-8', 'replace')
    try:
        from pypdf import PdfReader
    except ImportError:
        sys.exit('Hace falta pdftotext (poppler-utils) o pypdf para leer PDF.')
    return '\n'.join(p.extract_text() or '' for p in PdfReader(str(ruta)).pages)


def descargar(args):
    CORPUS.mkdir(exist_ok=True)
    registro_ruta = CORPUS / 'manifest.json'
    registro = json.loads(registro_ruta.read_text()) if registro_ruta.exists() else {}
    locales = dict(x.split('=', 1) for x in args.local or [])
    for n in cargar_fuentes()['normas']:
        destino = CORPUS / f"{n['id']}.txt"
        if destino.exists() and not args.refresh and n['id'] not in locales:
            continue
        if n['id'] in locales:
            origen, bruto = locales[n['id']], Path(locales[n['id']]).read_bytes()
        elif n.get('pdf'):
            origen = n['pdf']
            try:
                req = urllib.request.Request(origen, headers={'User-Agent': UA})
                bruto = urllib.request.urlopen(req, timeout=120).read()
            except Exception as e:  # el bloqueo se registra, no se elude
                print(f"BLOQUEO {n['id']}: {e}")
                registro[n['id']] = {'estado': 'bloqueado', 'url': origen, 'error': str(e), 'fecha': date.today().isoformat()}
                continue
        else:
            print(f"SIN FUENTE AUTOMÁTICA {n['id']}: {n.get('nota', '')}")
            continue
        if origen.lower().endswith('.pdf'):
            pdf = CORPUS / f"{n['id']}.pdf"
            pdf.write_bytes(bruto)
            texto = texto_pdf(pdf)
        else:
            texto = bruto.decode('utf-8', 'replace')
        destino.write_text(texto, encoding='utf-8')
        registro[n['id']] = {'estado': 'ok', 'url': origen, 'sha256': hashlib.sha256(bruto).hexdigest(),
                             'bytes': len(bruto), 'fecha': date.today().isoformat()}
        print(f"OK {n['id']} {len(bruto)} bytes")
    registro_ruta.write_text(json.dumps(registro, ensure_ascii=False, indent=2), encoding='utf-8')


def articulos(texto):
    """Devuelve el conjunto de etiquetas de artículo del cuerpo de la norma (sin transitorios)."""
    corte = re.search(r'^\s*(?:ART[IÍ]CULOS?\s+TRANSITORIOS?|TRANSITORIOS?)\s*$', texto, re.I | re.M)
    cuerpo = texto[:corte.start()] if corte else texto
    return {etiqueta(m['n'] + ' ' + (m['s'] or '')) for m in HEADING.finditer(cuerpo)}


def cargar_corpus():
    return {p.stem: p.read_text(encoding='utf-8') for p in CORPUS.glob('*.txt')}


def alias_a_id(fuentes):
    tabla = {}
    for n in fuentes['normas']:
        for a in n['alias'] + [n['id']]:
            tabla[norm(a)] = n['id']
    return tabla


def resolver_destino(texto, origen, tabla):
    d = norm(texto)
    if re.match(r'(esta|la presente) ley', d):
        return origen
    for alias in sorted(tabla, key=len, reverse=True):  # el alias más largo evita «Ley del Seguro Social» dentro de «... de 1973»
        if d.startswith(alias) or alias in d:
            return tabla[alias]
    return None


def etiquetas_lista(lista):
    partes = re.split(r'\s*(?:,|\by\b|\be\b|\bo\b)\s*', lista)
    return [etiqueta(p) for p in partes if p.strip()]


def extraer(corpus, fuentes):
    tabla = alias_a_id(fuentes)
    existentes = {k: articulos(v) for k, v in corpus.items()}
    filas = []
    for origen, texto in corpus.items():
        for m in REF.finditer(texto):
            destino = resolver_destino(m['destino'], origen, tabla)
            for art in etiquetas_lista(m['lista']):
                if destino is None:
                    estado = 'destino_fuera_de_alcance'
                elif destino not in corpus:
                    estado = 'destino_sin_texto'
                elif art in existentes[destino]:
                    estado = 'existe'
                else:
                    estado = 'articulo_no_encontrado'
                filas.append({'origen': origen, 'posicion': m.start(), 'fragmento': re.sub(r'\s+', ' ', m.group(0))[:160],
                              'destino': destino or '', 'articulo': art, 'estado': estado})
    return filas


def remisiones(args):
    corpus = cargar_corpus()
    if not corpus:
        sys.exit('No hay textos. Corré primero: python3 auditar_mx.py descargar')
    filas = extraer(corpus, cargar_fuentes())
    salida = HERE / 'remisiones.csv'
    with salida.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['origen', 'posicion', 'fragmento', 'destino', 'articulo', 'estado'])
        w.writeheader()
        w.writerows(filas)
    resumen = {}
    for r in filas:
        resumen[r['estado']] = resumen.get(r['estado'], 0) + 1
    print(json.dumps(resumen, ensure_ascii=False, indent=2))
    print(f'{len(filas)} remisiones en {salida}. Revisá a mano las «articulo_no_encontrado»: pueden ser errores del extractor, '
          'artículos derogados o remisiones rotas reales.')


def verificar_cita(cita, corpus, existentes):
    ley = cita['ley']
    if ley not in corpus:
        return 'sin_texto'
    faltan = [a for a in map(etiqueta, cita.get('articulos', [])) if a not in existentes[ley]]
    return 'no_encontrado: ' + ', '.join(faltan) if faltan else 'verificado'


def casos(args):
    datos = json.loads(CASOS.read_text(encoding='utf-8'))
    corpus = cargar_corpus()
    existentes = {k: articulos(v) for k, v in corpus.items()}
    for c in datos['casos']:
        if args.id and c['id'] != args.id:
            continue
        print(f"\n== {c['id']}: {c['titulo']}\n{c['situacion']}")
        print('Leyes aplicables:')
        for ley in c['leyes']:
            print(f"  - {ley['ley']} art. {', '.join(ley.get('articulos', [])) or '—'}: {ley['papel']}"
                  f" [{verificar_cita(ley, corpus, existentes)}]")
        print('Conflictos y problemas:')
        for t in c['tensiones']:
            print(f"  - ({t['tipo']}, {t['estado']}) {t['descripcion']}\n    Comprobar con: {t['comprobar_con']}")
            for url in t.get('fuentes', []):
                print(f'    Fuente: {url}')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('descargar')
    d.add_argument('--refresh', action='store_true')
    d.add_argument('--local', action='append', metavar='ID=RUTA', help='usar un archivo local para una norma')
    sub.add_parser('remisiones')
    c = sub.add_parser('casos')
    c.add_argument('--id')
    a = p.parse_args()
    {'descargar': descargar, 'remisiones': remisiones, 'casos': casos}[a.cmd](a)


if __name__ == '__main__':
    main()
