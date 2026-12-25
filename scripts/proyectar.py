#!/usr/bin/env python3
"""Proyección Vigía, método nuevo (diciembre de 2026).

Qué hace
  Para cada puerto del Paraná estima cuánto va a cambiar su altura en los próximos 1 a 15 días.
  Aprende de las alturas diarias del INA desde 1970 (entran las crecidas de 1983, 1992, 1998,
  2014, 2015-16 y 2019) y mira, en el propio puerto y en puertos de aguas arriba:
    - cuánto cambió el río en los últimos 3 días, del día 3 al 7 y del 7 al 14;
    - en los puertos más lejanos, también del día 14 al 21 y del 21 al 30 (una crecida grande
      tarda unas tres semanas en bajar de Corrientes a Santa Fe);
    - la altura de hoy en el puerto y en dos puertos de arriba (cuánta agua hay «cargada»).
  El cálculo es de árboles de decisión sumados (gradient boosting). A diferencia de la suma de
  pesos de ajustar_modelo.py, capta que el río no responde igual cuando está bajo que cuando ya
  desbordó al valle; por eso sigue mejor los saltos de una crecida.

Por qué se calcula acá y no en el celular
  El modelo ocupa demasiado para mandarlo a cada celular. Este programa corre en GitHub
  (.github/workflows/proyeccion.yml) y deja en data/proyeccion.json solo los números ya
  calculados. Se lo llama seguido, pero si el INA no publicó un dato nuevo termina en
  «sin cambios» sin recalcular. Si ese archivo falta o queda viejo, la app sigue usando
  data/modelo.json.

Modos
  python scripts/proyectar.py            calcula la proyección de hoy  -> data/proyeccion.json
  python scripts/proyectar.py evaluar    mide el error contra el pasado -> data/proyeccion_error.json
                                         (lento; alcanza con correrlo cada tanto)

El error (la banda) se mide igual que antes: el cálculo «adivina» períodos del pasado que no
usó para aprender, y se anota cuánto se equivocó; aparte, el mismo error solo en días en que el
puerto venía subiendo más de SUBE_7D m por semana.

Fuente: API pública del INA (alerta.ina.gob.ar) + data/historia_alturas.json.gz (1970 a nov. 2026).
"""
import datetime as dt, gzip, json, os, sys, time
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ajustar_modelo import fetch, daily   # misma lectura del INA y mismo relleno de huecos

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = 15
SUBE_7D = 0.15
BLOQUES = 5
K_EVAL = [1, 4, 7, 10, 15]          # horizontes en los que se mide el error; el resto se interpola
PARAMS = dict(max_iter=150, learning_rate=0.08, max_depth=4, min_samples_leaf=60, l2_regularization=1.0, random_state=0)
VENTANAS = [(0, 3), (3, 7), (7, 14)]
VENTANAS_LEJOS = [(14, 21), (21, 30)]


def cargar():
    """Alturas diarias de todos los puertos desde 1970 hasta hoy, como {id: vector}."""
    est = json.load(open(os.path.join(ROOT, "data/estaciones.json"), encoding="utf-8"))["estaciones"]
    est = [e for e in est if not e.get("marea")]
    with gzip.open(os.path.join(ROOT, "data/historia_alturas.json.gz"), "rt", encoding="utf-8") as f:
        hist = json.load(f)
    d0 = dt.date.fromisoformat(hist["desde"]); fin = dt.date.fromisoformat(hist["hasta"]); hoy = dt.date.today()
    cache = os.environ.get("VIGIA_CACHE_RECIENTE")
    nuevo = json.load(open(cache)) if cache and os.path.exists(cache) else {}
    S = {}
    for e in est:
        viejo = hist["series"].get(str(e["id"]))
        if viejo is None:
            continue
        if str(e["id"]) not in nuevo:
            try:
                # se piden 10 días de más hacia atrás para poder completar huecos en el empalme
                s = fetch(e["serie_id"], (fin - dt.timedelta(days=10)).isoformat(), (hoy + dt.timedelta(days=1)).isoformat())
            except Exception as ex:
                print("fallo", e["nombre"], ex, file=sys.stderr); s = {}
            nuevo[str(e["id"])] = {d.isoformat(): v for d, v in s.items()}
            time.sleep(0.3)
        s = {dt.date.fromisoformat(d): v for d, v in nuevo[str(e["id"])].items()}
        a0 = fin - dt.timedelta(days=10)
        for i in range(11):                      # el tramo de empalme también entra al relleno de huecos
            d = a0 + dt.timedelta(days=i); v = viejo[(d - d0).days]
            if v is not None and d not in s:
                s[d] = v
        rec = daily(s, a0, hoy)
        full = viejo[: (a0 - d0).days] + rec
        S[e["id"]] = np.array([np.nan if v is None else v for v in full], dtype=float)
    if cache:
        json.dump(nuevo, open(cache, "w"))
    return est, S, d0


def grupo(e, par, pil):
    """Puertos que mira cada puerto: él mismo, cinco de aguas arriba y, abajo de la confluencia, el río Paraguay."""
    i = par.index(e); ups = [par[j]["id"] for j in (i - 1, i - 2, i - 3, i - 5, i - 7) if j >= 0]
    paraguay = [pil] if (pil is not None and e["orden"] > 11) else []
    return [e["id"]] + ups + paraguay, ups[-2:] + paraguay, [e["id"]] + ups[1:2] + ups[-1:]


def entradas(S, e, par, pil, T):
    g, lejos, niv = grupo(e, par, pil); cols = []
    for s in g:
        for a, b in VENTANAS:
            cols.append(S[s][T - a] - S[s][T - b])
    for s in lejos:
        for a, b in VENTANAS_LEJOS:
            cols.append(S[s][T - a] - S[s][T - b])
    for s in niv:
        cols.append(S[s][T])
    return np.stack(cols, 1)     # los datos que falten quedan como «sin dato»: el método los tolera


def tabla(S, e, par, pil):
    hd = S[e["id"]]; n = len(hd); T = np.arange(40, n)
    T = T[~np.isnan(hd[T]) & ~np.isnan(hd[T - 7])]
    X = entradas(S, e, par, pil, T); Y = np.full((len(T), H), np.nan)
    for k in range(1, H + 1):
        m = T + k < n
        Y[m, k - 1] = hd[T[m] + k] - hd[T[m]]
    return T, X, Y, (hd[T] - hd[T - 7]) > SUBE_7D


def rmse(e, minimo=30):
    e = e[~np.isnan(e)]
    return round(float(np.sqrt(np.mean(e * e))), 3) if len(e) >= minimo else None


def evaluar(est, S, d0):
    par = sorted([e for e in est if e.get("rio", "").startswith("Paraná")], key=lambda e: e["orden"])
    pil = next((e["id"] for e in est if e["nombre"] == "Puerto Pilcomayo"), None)
    viejo = json.load(open(os.path.join(ROOT, "data/modelo.json"), encoding="utf-8"))["estaciones"]
    desde2010 = (dt.date(2010, 1, 1) - d0).days
    out = {}
    for e in par:
        T, X, Y, sube = tabla(S, e, par, pil)
        edges = np.linspace(T[0], T[-1] + 1, BLOQUES + 1).astype(int); E = np.full(Y.shape, np.nan)
        for f in range(BLOQUES):
            lo, hi = edges[f], edges[f + 1]; te = (T >= lo) & (T < hi); tr = (T < lo - H) | (T >= hi + H)
            for k in K_EVAL:
                m = ~np.isnan(Y[tr, k - 1])
                g = HistGradientBoostingRegressor(**PARAMS).fit(X[tr][m], Y[tr, k - 1][m])
                E[te, k - 1] = g.predict(X[te]) - Y[te, k - 1]
        rec = T >= desde2010      # se compara en los mismos años que usa hoy modelo.json
        err = {k: rmse(E[rec, k - 1]) for k in K_EVAL}; err_s = {k: rmse(E[rec & sube, k - 1]) for k in K_EVAL}
        V = viejo.get(str(e["id"]), {}); ve = V.get("err")
        # el método nuevo se usa solo donde le gana al actual en la suma de 4, 7 y 10 días
        gana = bool(ve) and all(err[k] is not None and ve[k - 1] is not None for k in (4, 7, 10)) and sum(err[k] for k in (4, 7, 10)) < sum(ve[k - 1] for k in (4, 7, 10))
        out[str(e["id"])] = {"nombre": e["nombre"], "usar": gana, "err": err, "err_sube": err_s,
                             "err_actual": {k: (ve[k - 1] if ve else None) for k in K_EVAL}, "n": int(rec.sum()), "n_sube": int((rec & sube).sum())}
        print(f'{e["nombre"]:24s} {"NUEVO " if gana else "actual"} nuevo {[err[k] for k in K_EVAL]} actual {[ve[k-1] if ve else None for k in K_EVAL]}', file=sys.stderr, flush=True)
        json.dump({"medido": dt.date.today().isoformat(), "horizontes": K_EVAL, "sube_7d": SUBE_7D, "estaciones": out},
                  open(os.path.join(ROOT, "data/proyeccion_error.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def interp(d, k):
    """Error a k días, interpolando entre los horizontes medidos."""
    ks = sorted(int(x) for x in d if d[x] is not None)
    if not ks:
        return None
    return float(np.interp(k, ks, [d[str(x)] if str(x) in d else d[x] for x in ks]))


def proyectar(est, S, d0):
    par = sorted([e for e in est if e.get("rio", "").startswith("Paraná")], key=lambda e: e["orden"])
    pil = next((e["id"] for e in est if e["nombre"] == "Puerto Pilcomayo"), None)
    errs = json.load(open(os.path.join(ROOT, "data/proyeccion_error.json"), encoding="utf-8"))["estaciones"]
    ruta = os.path.join(ROOT, "data/proyeccion.json")
    nombre = {x["id"]: x["nombre"] for x in est}
    todo = []
    for e in par:
        info = errs.get(str(e["id"]))
        if not info or not info.get("usar"):
            continue
        hd = S[e["id"]]; ult = np.where(~np.isnan(hd))[0]
        if not len(ult):
            continue
        t = int(ult[-1]); fecha_t = d0 + dt.timedelta(days=t)
        if (dt.date.today() - fecha_t).days > 3 or np.isnan(hd[t - 7]):
            continue                      # sin dato reciente no se proyecta
        todo.append((e, info, hd, t, fecha_t))
    # si el INA no publicó nada nuevo desde la última corrida, no hace falta recalcular
    try:
        previo = json.load(open(ruta, encoding="utf-8"))["estaciones"]
    except Exception:
        previo = None
    if previo is not None and len(sys.argv) < 2 and set(previo) == {str(x[0]["id"]) for x in todo} and all(
            previo[str(e["id"])].get("dato") == f.isoformat() and previo[str(e["id"])].get("altura") == round(float(hd[t]), 2)
            and "mira" in previo[str(e["id"])] for e, _, hd, t, f in todo):
        print("sin cambios: el INA no publicó datos nuevos", file=sys.stderr)
        return
    out = {}
    for e, info, hd, t, fecha_t in todo:
        T, X, Y, _ = tabla(S, e, par, pil)
        x0 = entradas(S, e, par, pil, np.array([t]))
        sube = bool(hd[t] - hd[t - 7] > SUBE_7D)
        tab = info["err_sube"] if sube and any(v is not None for v in info["err_sube"].values()) else info["err"]
        pts = []
        for k in range(1, H + 1):
            m = ~np.isnan(Y[:, k - 1])
            g = HistGradientBoostingRegressor(**PARAMS).fit(X[m], Y[m, k - 1])
            c = float(hd[t] + g.predict(x0)[0]); er = interp(tab, k)
            pts.append({"fecha": (fecha_t + dt.timedelta(days=k)).isoformat(), "central": round(c, 2),
                        "min": round(c - er, 2) if er is not None else None, "max": round(c + er, 2) if er is not None else None})
        mira = [nombre[i] for i in grupo(e, par, pil)[0] if i != e["id"] and i in nombre]
        out[str(e["id"])] = {"nombre": e["nombre"], "dato": fecha_t.isoformat(), "altura": round(float(hd[t]), 2), "sube": sube, "mira": mira, "puntos": pts}
        print(f'{e["nombre"]:24s} hoy {hd[t]:.2f} -> 7 días {pts[6]["central"]:.2f} | 15 días {pts[14]["central"]:.2f}', file=sys.stderr, flush=True)
    doc = {"generado": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "metodo": "árboles (gradient boosting) sobre alturas del INA desde 1970",
           "nota": "Proyección Vigía ya calculada, por puerto: 'puntos' trae la altura estimada (central) y su banda (min, max) para cada uno de los próximos 15 días a partir de 'dato'; 'mira' son los puertos de aguas arriba que entran al cálculo. Solo figuran los puertos donde este método le gana al de modelo.json al probarlo contra el pasado; en el resto la app sigue con modelo.json.",
           "desde": d0.isoformat(), "estaciones": out}
    json.dump(doc, open(ruta, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("proyeccion.json escrito:", len(out), "puertos", file=sys.stderr)


if __name__ == "__main__":
    est, S, d0 = cargar()
    (evaluar if len(sys.argv) > 1 and sys.argv[1] == "evaluar" else proyectar)(est, S, d0)
