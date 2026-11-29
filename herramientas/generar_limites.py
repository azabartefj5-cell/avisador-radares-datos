#!/usr/bin/env python3
"""
Límites de velocidad de todas las carreteras de España, en teselas, para que el móvil
muestre el límite de la vía por la que vas.

Cada tesela cubre 0,1° x 0,1° (unos 11 x 9 km) y se guarda como t/<lat>_<lon>.json.gz,
con lat y lon en décimas de grado (p. ej. t/404_-37.json.gz = 40.4..40.5 N, -3.7..-3.6).
El móvil solo descarga las teselas por las que pasa.

Contenido de una tesela: {"v": 1, "s": [[límite_adelante, límite_atrás, sentido, "polilínea"], ...]}
  - límites en km/h; 0 = desconocido
  - sentido: 1 = solo en el sentido de la polilínea, 0 = doble sentido
  - se incluyen también las calles sin límite conocido, para no confundirlas con la de al lado

Origen del límite, de más a menos fiable:
  1. maxspeed (o maxspeed:forward / :backward) de OpenStreetMap;
  2. por tipo de vía según el Reglamento General de Circulación (desde 2021):
     autopista/autovía 120, calle residencial 30, calle de coexistencia 20.
  El resto (carreteras convencionales y avenidas sin etiquetar) queda como desconocido:
  su límite depende de si es travesía, del número de carriles... y no se puede adivinar.

Uso:
    python herramientas/generar_limites.py --pbf carreteras.osm.pbf --salida build/limites
"""
import argparse
import gzip
import json
import math
import os
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generar_radares import VIAS, codificar_polilinea, numero, sentido_via, simplificar  # noqa: E402

TESELA = 0.1
POR_TIPO = {"motorway": 120, "living_street": 20, "residential": 30}


def tesela(lat, lon):
    return math.floor(lat / TESELA), math.floor(lon / TESELA)


def limites(tags):
    """(adelante, atrás, origen) en km/h; 0 si no se sabe."""
    general = numero(tags.get("maxspeed"))
    adelante = numero(tags.get("maxspeed:forward")) or general
    atras = numero(tags.get("maxspeed:backward")) or general
    if adelante or atras:
        return adelante or 0, atras or 0, "etiqueta"
    por_tipo = POR_TIPO.get(tags.get("highway", ""))
    if por_tipo:
        return por_tipo, por_tipo, "tipo de vía"
    return 0, 0, "desconocido"


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    argp = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    argp.add_argument("--pbf", required=True)
    argp.add_argument("--salida", required=True)
    args = argp.parse_args()
    import osmium

    inicio = time.monotonic()
    patron = re.compile(VIAS)
    teselas = defaultdict(list)
    origenes = Counter()
    procesador = (osmium.FileProcessor(args.pbf, osmium.osm.NODE | osmium.osm.WAY)
                  .with_locations()
                  .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
                  .with_filter(osmium.filter.KeyFilter("highway")))
    for w in procesador:
        tags = w.tags
        if not patron.match(tags.get("highway", "")) or tags.get("area") == "yes":
            continue
        if tags.get("access") in ("no", "private") or tags.get("motor_vehicle") in ("no", "private"):
            continue
        if not all(nd.location.valid() for nd in w.nodes):
            continue
        puntos = [(nd.location.lat, nd.location.lon) for nd in w.nodes]
        if len(puntos) < 2:
            continue
        etiquetas = {k: tags.get(k) for k in ("highway", "maxspeed", "maxspeed:forward", "maxspeed:backward",
                                               "oneway", "junction") if tags.get(k) is not None}
        adelante, atras, origen = limites(etiquetas)
        origenes[origen] += 1
        sentido = sentido_via(etiquetas)
        if sentido == -1:  # se guarda siempre en el sentido de circulación
            puntos.reverse()
            adelante, atras = atras, adelante
        poli = codificar_polilinea(simplificar(puntos, 3.0))
        registro = [adelante, atras if sentido == 0 else 0, 1 if sentido else 0, poli]
        for t in {tesela(la, lo) for la, lo in puntos}:
            teselas[t].append(registro)
    print(f"[{(time.monotonic() - inicio) / 60:.1f} min] {sum(origenes.values())} vías · origen del límite: {dict(origenes)}")

    if os.path.exists(args.salida):
        shutil.rmtree(args.salida)
    os.makedirs(os.path.join(args.salida, "t"))
    total = 0
    for (i, j), registros in teselas.items():
        datos = gzip.compress(json.dumps({"v": 1, "s": registros}, separators=(",", ":")).encode(), 9, mtime=0)
        with open(os.path.join(args.salida, "t", f"{i}_{j}.json.gz"), "wb") as f:
            f.write(datos)
        total += len(datos)
    version = {"formato": 1, "generado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "tesela_grados": TESELA, "teselas": len(teselas), "bytes": total, "origen": dict(origenes)}
    with open(os.path.join(args.salida, "version.json"), "w", encoding="utf-8") as f:
        json.dump(version, f, ensure_ascii=False, indent=1)
    mayor = max(teselas.items(), key=lambda kv: len(kv[1]))
    print(f"[{(time.monotonic() - inicio) / 60:.1f} min] {len(teselas)} teselas, {total / 1e6:.1f} MB en total "
          f"(la más llena {mayor[0]}: {len(mayor[1])} vías)")


if __name__ == "__main__":
    main()
