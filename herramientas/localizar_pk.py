"""
Del punto kilométrico (carretera + PK) a coordenadas, sobre la red de OpenStreetMap.

Anclas: puntos con coordenadas y PK conocidos de la misma carretera (radares oficiales
de la DGT y del SCT, e hitos kilométricos de OSM). Para un PK se buscan las dos anclas
que lo rodean, se recorre la carretera entre ellas por el mapa (camino más corto por
vías con esa referencia) y se reparte la distancia en proporción a los kilómetros.

Si el recorrido no cuadra con los kilómetros (un hito mal etiquetado, otra carretera con
la misma referencia en otra provincia), se prueba con el siguiente par de anclas.
"""
import heapq
import math
from collections import defaultdict

MAX_HUECO_KM = 15        # anclas a más de esta distancia (en PK) no sirven
MAX_EXTRAPOLAR_KM = 2    # fuera de las anclas solo se acepta si queda muy cerca de una
MAX_ENGANCHE_M = 150     # ancla a más de esto de la carretera: no es de esta carretera
MAX_PUENTE_M = 800       # huecos de la carretera en el mapa (rotondas, travesías sin referencia)
DUPLICADO_LEJOS_M = 250  # el mismo km en dos sitios distintos: no se sabe cuál es, se descarta
RAZON_MIN, RAZON_MAX = 0.75, 1.35  # longitud por el mapa / diferencia de PK


def _dist(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371008.8 * math.asin(math.sqrt(h))


class GrafoCarretera:
    """Todas las vías con una referencia (p. ej. N-301) como grafo no dirigido."""

    CELDA = 0.01

    def __init__(self, vias):
        self.coords = {}
        self.vecinos = defaultdict(list)
        self.celdas = defaultdict(list)
        for v in vias:
            puntos = [(g["lat"], g["lon"]) for g in v["geometry"]]
            for n, p in zip(v["nodes"], puntos):
                if n not in self.coords:
                    self.coords[n] = p
                    self.celdas[(int(p[0] / self.CELDA), int(p[1] / self.CELDA))].append(n)
            for (a, pa), (b, pb) in zip(zip(v["nodes"], puntos), zip(v["nodes"][1:], puntos[1:])):
                d = _dist(pa, pb)
                self.vecinos[a].append((b, d))
                self.vecinos[b].append((a, d))
        self._unir_huecos()

    def _unir_huecos(self):
        """
        En el mapa la carretera pierde su referencia en rotondas y travesías, y queda partida.
        Cada extremo suelto se une con el punto más cercano de otro trozo (si está cerca).
        """
        componente = {}
        for inicio in self.coords:
            if inicio in componente:
                continue
            pila = [inicio]
            componente[inicio] = inicio
            while pila:
                n = pila.pop()
                for w, _ in self.vecinos[n]:
                    if w not in componente:
                        componente[w] = inicio
                        pila.append(w)
        if len(set(componente.values())) <= 1:
            return
        extremos = [n for n in self.coords if len(self.vecinos[n]) <= 1]
        radio = int(MAX_PUENTE_M / 1000 / 111 / self.CELDA) + 1
        for n in extremos:
            p = self.coords[n]
            ci, cj = int(p[0] / self.CELDA), int(p[1] / self.CELDA)
            mejor = None
            for i in range(ci - radio, ci + radio + 1):
                for j in range(cj - radio, cj + radio + 1):
                    for w in self.celdas.get((i, j), ()):
                        if componente[w] == componente[n]:
                            continue
                        d = _dist(p, self.coords[w])
                        if d <= MAX_PUENTE_M and (mejor is None or d < mejor[0]):
                            mejor = (d, w)
            if mejor:
                d, w = mejor
                self.vecinos[n].append((w, d * 1.1))
                self.vecinos[w].append((n, d * 1.1))

    def nodo_cercano(self, p, max_m=MAX_ENGANCHE_M):
        ci, cj = int(p[0] / self.CELDA), int(p[1] / self.CELDA)
        mejor = None
        for i in range(ci - 1, ci + 2):
            for j in range(cj - 1, cj + 2):
                for n in self.celdas.get((i, j), ()):
                    d = _dist(p, self.coords[n])
                    if d <= max_m and (mejor is None or d < mejor[0]):
                        mejor = (d, n)
        return mejor[1] if mejor else None

    def camino(self, origen, destino, max_m):
        """Camino más corto (lista de nodos) o None si es más largo que max_m."""
        dist, previo, cola = {origen: 0.0}, {}, [(0.0, origen)]
        while cola:
            d, n = heapq.heappop(cola)
            if n == destino:
                nodos = [n]
                while n in previo:
                    n = previo[n]
                    nodos.append(n)
                return list(reversed(nodos)), d
            if d > dist.get(n, math.inf) or d > max_m:
                continue
            for w, peso in self.vecinos[n]:
                nd = d + peso
                if nd < dist.get(w, math.inf):
                    dist[w], previo[w] = nd, n
                    heapq.heappush(cola, (nd, w))
        return None


class Localizador:
    def __init__(self, vias, anclas, normalizar_ref, refs_de):
        """
        vias: vías de OSM (formato Overpass) que incluyen las carreteras a localizar.
        anclas: {ref normalizada: [((lat, lon), pk_km), ...]}.
        """
        self.normalizar_ref = normalizar_ref
        por_ref = defaultdict(list)
        for v in vias:
            for r in refs_de(v.get("tags", {})):
                por_ref[r].append(v)
        self._vias = por_ref
        self._grafos = {}
        self._anclas = anclas

    def _grafo(self, ref):
        if ref not in self._grafos:
            self._grafos[ref] = GrafoCarretera(self._vias.get(ref, [])) if ref in self._vias else None
        return self._grafos[ref]

    def _anclas_enganchadas(self, ref, grafo):
        clave = ("enganchadas", ref)
        if clave not in self._grafos:
            por_km = defaultdict(list)
            for p, km in self._anclas.get(ref, []):
                n = grafo.nodo_cercano(p)
                if n is not None:
                    por_km[round(km, 2)].append(n)
            lista = []
            for km, nodos in por_km.items():
                puntos = [grafo.coords[n] for n in nodos]
                if max(_dist(a, b) for a in puntos for b in puntos) > DUPLICADO_LEJOS_M:
                    continue  # p. ej. dos «km 0» en sitios distintos
                lista.append((km, nodos[0]))
            lista.sort()
            self._grafos[clave] = lista
        return self._grafos[clave]

    def _pares(self, ref, pk):
        """Pares de anclas (debajo, encima) alrededor del PK, de más a menos ajustados."""
        grafo = self._grafo(ref)
        if grafo is None:
            return grafo, []
        anclas = self._anclas_enganchadas(ref, grafo)
        debajo = sorted([a for a in anclas if a[0] <= pk and pk - a[0] <= MAX_HUECO_KM], key=lambda a: pk - a[0])[:4]
        encima = sorted([a for a in anclas if a[0] >= pk and a[0] - pk <= MAX_HUECO_KM], key=lambda a: a[0] - pk)[:4]
        pares = [(a, b) for a in debajo for b in encima if b[0] - a[0] >= 0.2 or a[1] == b[1]]
        pares.sort(key=lambda par: par[1][0] - par[0][0])
        return grafo, pares

    def recorrido(self, ref, pk_a, pk_b):
        """Polilínea de la carretera entre dos PK (en el orden pedido), o None."""
        ref = self.normalizar_ref(ref)
        ini, fin = self.nodo(ref, pk_a), self.nodo(ref, pk_b)
        if ini is None or fin is None:
            return None
        grafo = self._grafo(ref)
        hallado = grafo.camino(ini, fin, abs(pk_b - pk_a) * 1000 * RAZON_MAX + 2000)
        if hallado is None:
            return None
        nodos, longitud = hallado
        if abs(pk_b - pk_a) > 0.5 and not (RAZON_MIN <= longitud / (abs(pk_b - pk_a) * 1000) <= RAZON_MAX):
            return None
        return [grafo.coords[n] for n in nodos]

    def nodo(self, ref, pk):
        """Nodo de la red en el PK (para recorridos)."""
        hallado = self._situar(self.normalizar_ref(ref), pk)
        return hallado[1] if hallado else None

    def punto(self, ref, pk):
        """(lat, lon) del PK, o None si no hay anclas fiables alrededor."""
        hallado = self._situar(self.normalizar_ref(ref), pk)
        return hallado[0] if hallado else None

    def _situar(self, ref, pk):
        """((lat, lon), nodo de la red más cercano por el recorrido) o None."""
        grafo, pares = self._pares(ref, pk)
        for (km_a, n_a), (km_b, n_b) in pares:
            if n_a == n_b or km_b - km_a < 0.05:
                if abs(pk - km_a) < 0.05:
                    return grafo.coords[n_a], n_a
                continue
            hallado = grafo.camino(n_a, n_b, (km_b - km_a) * 1000 * RAZON_MAX + 300)
            if hallado is None:
                continue
            nodos, longitud = hallado
            if not (RAZON_MIN <= longitud / ((km_b - km_a) * 1000) <= RAZON_MAX):
                continue
            return _a_lo_largo(grafo, nodos, longitud * (pk - km_a) / (km_b - km_a))
        # Sin pareja de anclas que cuadre: desde la más cercana, si está a menos de 2 km.
        return self._extrapolar(ref, pk, grafo)

    def _extrapolar(self, ref, pk, grafo):
        """PK justo antes de la primera ancla o después de la última (inicio o final de carretera)."""
        if grafo is None:
            return None
        anclas = self._anclas_enganchadas(ref, grafo)
        cerca = [a for a in anclas if abs(a[0] - pk) <= MAX_EXTRAPOLAR_KM]
        if not cerca:
            return None
        km_a, n_a = min(cerca, key=lambda a: abs(a[0] - pk))
        # La otra ancla da el sentido en que crecen los kilómetros.
        otra = next((a for a in sorted(anclas, key=lambda a: abs(a[0] - km_a)) if abs(a[0] - km_a) >= 0.5 and abs(a[0] - km_a) <= MAX_HUECO_KM), None)
        if otra is None:
            return None
        hallado = grafo.camino(n_a, otra[1], abs(otra[0] - km_a) * 1000 * RAZON_MAX + 300)
        if hallado is None:
            return None
        nodos, longitud = hallado
        if not (RAZON_MIN <= longitud / (abs(otra[0] - km_a) * 1000) <= RAZON_MAX):
            return None
        hacia_otra = (otra[0] > km_a) == (pk > km_a)
        metros = abs(pk - km_a) * 1000
        if hacia_otra:
            return _a_lo_largo(grafo, nodos, metros)
        # Hacia el otro lado: se sigue la carretera alejándose del camino a la otra ancla.
        return _avanzar(grafo, n_a, nodos[1] if len(nodos) > 1 else None, metros)


def _a_lo_largo(grafo, nodos, metros):
    """Punto a tantos metros por el recorrido, y el nodo del recorrido más cercano a él."""
    hecho = 0.0
    for a, b in zip(nodos, nodos[1:]):
        pa, pb = grafo.coords[a], grafo.coords[b]
        d = _dist(pa, pb)
        if hecho + d >= metros and d > 0:
            t = (metros - hecho) / d
            return (pa[0] + (pb[0] - pa[0]) * t, pa[1] + (pb[1] - pa[1]) * t), (a if t < 0.5 else b)
        hecho += d
    return grafo.coords[nodos[-1]], nodos[-1]


def _avanzar(grafo, inicio, evitar, metros):
    """Recorre la carretera desde inicio sin volver por evitar, eligiendo siempre el tramo más recto."""
    previo, actual, hecho = evitar, inicio, 0.0
    for _ in range(5000):
        opciones = [(w, d) for w, d in grafo.vecinos[actual] if w != previo]
        if not opciones:
            return None
        w, d = opciones[0]
        if hecho + d >= metros:
            pa, pb = grafo.coords[actual], grafo.coords[w]
            t = (metros - hecho) / d if d else 0
            return (pa[0] + (pb[0] - pa[0]) * t, pa[1] + (pb[1] - pa[1]) * t), (actual if t < 0.5 else w)
        hecho += d
        previo, actual = actual, w
    return None
