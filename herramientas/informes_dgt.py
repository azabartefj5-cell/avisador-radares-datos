"""
Informes en PDF de la DGT («Equipos y tramos de vigilancia», dgt.es):

  * Puntos y tramos de control de velocidad: radares fijos, de tramo y los tramos de
    carretera donde la DGT pone radares móviles (incluidos los camuflados), con
    carretera, PK y sentido (creciente / decreciente / ambos).
  * Equipos automáticos de detección de infracciones: cámaras de cinturón y móvil,
    de semáforo en rojo y de stop, con carretera, PK y sentido (C / D).

No traen coordenadas: el punto se calcula después con el PK (ver localizar_pk.py).
El texto se saca con pdftotext -raw (poppler), que respeta el orden de las celdas.
"""
import os
import re
import subprocess
import urllib.parse
import urllib.request

PAGINA = "https://www.dgt.es/conoce-el-estado-del-trafico/vigilancia-y-control/equipos-y-tramos-de-vigilancia/index.html"
AGENTE = "Mozilla/5.0 (avisador-radares)"


def _descargar(url, timeout=120):
    peticion = urllib.request.Request(url, headers={"User-Agent": AGENTE})
    with urllib.request.urlopen(peticion, timeout=timeout) as r:
        return r.read()


def obtener_informes(cache):
    """
    Descarga los dos PDF (sus nombres llevan la fecha, así que se buscan en la página)
    y devuelve (texto_velocidad, texto_equipos). Si la web falla, usa la última copia.
    """
    rutas = {"velocidad": os.path.join(cache, "dgt_velocidad.pdf"), "equipos": os.path.join(cache, "dgt_equipos.pdf")}
    try:
        html = _descargar(PAGINA).decode("utf-8", "replace")
        enlaces = re.findall(r'href="([^"]+\.pdf)"', html)
        buscar = {"velocidad": "CINEMOMETROS", "equipos": "EQUIPOS"}
        for clave, patron in buscar.items():
            enlace = next((e for e in enlaces if patron in e.upper().split("/")[-1]), None)
            if enlace is None:
                raise RuntimeError(f"no se encuentra el informe {patron} en la página")
            datos = _descargar(urllib.parse.urljoin(PAGINA, enlace))
            if not datos.startswith(b"%PDF"):
                raise RuntimeError(f"{patron}: no es un PDF")
            with open(rutas[clave], "wb") as f:
                f.write(datos)
    except Exception as e:  # noqa: BLE001
        if not all(os.path.exists(r) for r in rutas.values()):
            raise SystemExit(f"No se pudieron descargar los informes de la DGT: {e}")
        print(f"  Los informes de la DGT no se pudieron descargar ({str(e)[:80]}); se usa la copia anterior.", flush=True)
    return tuple(_texto_pdf(rutas[c]) for c in ("velocidad", "equipos"))


def _texto_pdf(ruta):
    salida = subprocess.run(["pdftotext", "-raw", "-enc", "UTF-8", ruta, "-"], capture_output=True, check=True)
    return salida.stdout.decode("utf-8", "replace")


def _num(texto):
    return float(texto.replace(",", "."))


_FILA_VELOCIDAD = re.compile(
    r"^(?P<prov>.+?) (?P<ctra>\S+) Radar (?P<tipo>Fijo|Móvil|Tramo) (?P<pk>[\d.]+)(?: - (?P<pk2>[\d.]+))?"
    r"(?: \((?P<long>[\d.]+) m\))? (?P<sent>Creciente|Decreciente|Ambos) \d\d/\d\d/\d{4}$")


def leer_informe_velocidad(texto):
    """
    Filas {provincia, carretera, tipo F|M|T, pk, pk_fin, longitud_m, sentido C|D|A}.
    En los tramos la longitud viene en otra línea («(5.638 m)»): se juntan las líneas.
    """
    lineas = [l.strip() for l in texto.split("\n")]
    filas, i = [], 0
    while i < len(lineas):
        linea = lineas[i]
        if re.search(r"Radar Tramo [\d.]+$", linea) and i + 2 < len(lineas):
            linea = f"{linea} {lineas[i + 1]} {lineas[i + 2]}"
            i += 2
        i += 1
        m = _FILA_VELOCIDAD.match(linea)
        if not m:
            continue
        pk = float(m["pk"])
        pk_fin = float(m["pk2"]) if m["pk2"] else None
        # La longitud usa punto de miles ("5.638 m" = 5638 m)
        longitud = int(m["long"].replace(".", "")) if m["long"] else None
        filas.append({
            "provincia": m["prov"], "carretera": m["ctra"], "tipo": {"Fijo": "F", "Móvil": "M", "Tramo": "T"}[m["tipo"]],
            "pk": pk, "pk_fin": pk_fin, "longitud_m": longitud,
            "sentido": {"Creciente": "C", "Decreciente": "D", "Ambos": "A"}[m["sent"]],
        })
    return filas


_FILA_EQUIPO = re.compile(r"^(?P<prov>.+?) (?P<ctra>[A-Z][A-Z0-9-]*) (?P<pk>\d+(?:[.,]\d+)?) (?P<sent>[CD]) (?P<equipo>.+)$")
_EQUIPOS = [("C", r"cintur|m[oó]vil"), ("S", r"rojo|sem[aá]foro"), ("P", r"stop")]


def leer_equipos(texto):
    """Filas {provincia, carretera, pk, sentido C|D, clase C (cinturón y móvil) | S (semáforo) | P (stop)}."""
    filas = []
    for linea in texto.split("\n"):
        m = _FILA_EQUIPO.match(linea.strip())
        if not m:
            continue
        clase = next((c for c, patron in _EQUIPOS if re.search(patron, m["equipo"], re.IGNORECASE)), None)
        if clase is None:
            continue
        filas.append({"provincia": m["prov"], "carretera": m["ctra"], "pk": _num(m["pk"]), "sentido": m["sent"], "clase": clase})
    return filas
