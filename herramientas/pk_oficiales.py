"""
Puntos kilométricos oficiales del IGN (CartoCiudad), para situar en el mapa lo que la DGT
solo publica como «carretera + PK».

El geocodificador de CartoCiudad (www.cartociudad.es, datos CC BY 4.0 © IGN) tiene cada
kilómetro entero de las carreteras como una dirección más: buscar «M-103 10» devuelve
«M-103 km 10 (Algete)» con sus coordenadas. Se piden solo los kilómetros necesarios y
se guardan en caché (herramientas/cache/pk_cartociudad.json): los PK no cambian.
"""
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request

URL = "https://www.cartociudad.es/geocoder/api/geocoder/candidatesJsonp"
AGENTE = "avisador-radares (datos abiertos)"
ROMANOS = {"I": "1", "II": "2", "III": "3", "IV": "4", "V": "5", "VI": "6"}
REINTENTAR_FALLIDOS_DIAS = 60


def ref_cartociudad(ref):
    """'NI' / 'N-I' -> 'N-1', 'N340A' -> 'N-340A', 'CM220' -> 'CM-220', 'A-7' -> 'A-7'."""
    r = ref.upper().replace(" ", "").replace("-", "")
    m = re.match(r"^([A-Z]+?)(I{1,3}|IV|VI?|\d+[A-Z]?)$", r)
    if not m:
        return ref.upper()
    letras, numero = m.groups()
    return f"{letras}-{ROMANOS.get(numero, numero)}"


def _plano(texto):
    texto = unicodedata.normalize("NFD", texto or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z/ ]", "", texto)


def misma_provincia(a, b):
    """'ALMERÍA' ~ 'Almería', 'Alicante' ~ 'Alacant/Alicante', 'Baleares' ~ 'Illes Balears'."""
    partes_a = {p.strip() for p in _plano(a).split("/") if p.strip()}
    partes_b = {p.strip() for p in _plano(b).split("/") if p.strip()}
    for x in partes_a:
        for y in partes_b:
            if x == y or x in y or y in x or x[:5] == y[:5]:
                return True
    return False


class PkOficiales:
    def __init__(self, ruta_cache, sin_red=False):
        self.ruta = ruta_cache
        self.sin_red = sin_red
        self.cache = {}
        if os.path.exists(ruta_cache):
            with open(ruta_cache, encoding="utf-8") as f:
                self.cache = json.load(f)
        self.consultas = 0
        self.fallos_red = 0

    def guardar(self):
        temporal = self.ruta + ".tmp"
        with open(temporal, "w", encoding="utf-8") as f:
            json.dump(self.cache, f, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        os.replace(temporal, self.ruta)

    def punto(self, ref, km, provincia):
        """(lat, lon) del km entero oficial de esa carretera, o None."""
        ref_c = ref_cartociudad(ref)
        clave = f"{ref_c}|{km}|{_plano(provincia)}"
        guardado = self.cache.get(clave)
        if guardado is not None:
            if guardado.get("p"):
                return tuple(guardado["p"])
            if self.sin_red or time.time() - guardado.get("t", 0) < REINTENTAR_FALLIDOS_DIAS * 86400:
                return None
        if self.sin_red or self.fallos_red >= 20:
            return None
        resultado = self._consultar(ref_c, km, provincia)
        if resultado is False:  # fallo de red: no se guarda, se reintentará
            return None
        self.cache[clave] = {"p": list(resultado) if resultado else None, "t": int(time.time())}
        if self.consultas % 50 == 0:
            self.guardar()
        return resultado

    def _consultar(self, ref_c, km, provincia):
        base = re.sub(r"[A-Z]$", "", ref_c) if re.search(r"\d[A-Z]$", ref_c) else ref_c
        objetivo = ref_c.replace("-", "")
        for intento in range(3):
            try:
                consulta = urllib.parse.urlencode({"q": f"{base} {km}", "limit": 15})
                peticion = urllib.request.Request(f"{URL}?{consulta}", headers={"User-Agent": AGENTE})
                with urllib.request.urlopen(peticion, timeout=30) as r:
                    texto = r.read().decode("utf-8", "replace")
                self.consultas += 1
                time.sleep(0.1)
                datos = json.loads(texto[texto.index("(") + 1:texto.rindex(")")])
                break
            except Exception:  # noqa: BLE001
                time.sleep(5 * (intento + 1))
        else:
            self.fallos_red += 1
            return False
        candidatos = []
        for x in datos:
            if x.get("type") != "portal":
                continue
            m = re.match(r"^([A-Za-z]+-?[0-9]+[A-Za-z]?) km (\d+)\b", x.get("address", ""))
            if not m or m.group(1).upper().replace("-", "") != objetivo or int(m.group(2)) != km:
                continue
            candidatos.append(x)
        if not candidatos:
            return None
        en_provincia = [x for x in candidatos if misma_provincia(x.get("province"), provincia)]
        if en_provincia:
            candidatos = en_provincia
        elif len({_plano(x.get("province")) for x in candidatos}) > 1:
            return None  # la misma referencia en varias provincias y ninguna es la buscada
        x = candidatos[0]
        return (round(x["lat"], 6), round(x["lng"], 6))
