#!/usr/bin/env python3
"""Registro interno de aciertos de la Proyección Vigía (no se muestra en la app).

Qué hace, cada vez que corre (.github/workflows/proyeccion.yml, después de proyectar.py):
  1. Anota lo que la Proyección Vigía estimó hoy para dentro de 1, 4, 7, 10 y 15 días en cada
     puerto (una sola vez por fecha de dato y por método), y de qué método salió.
  2. Anota cada pronóstico nuevo del INA que aparece en data/contexto.json.
  3. Cuando llega el día estimado y el INA publicó la altura real, la anota al lado.
  4. Rehace el resumen por puerto: error típico y sesgo en centímetros, cuántas veces la altura
     real cayó dentro de la banda, y lo mismo para dos comparaciones: suponer que el río no
     cambia y el pronóstico del INA. Si la Vigía se desfasa, deja un aviso.

Archivos
  data/registro_proyeccion.json   todas las anotaciones (crece de a poco)
  data/registro_resumen.json      el resumen, corto, para leer de un vistazo

No cambia el cálculo: solo mide. El cálculo aprende aparte (proyectar.py se rehace con todas las
alturas hasta hoy y los lunes vuelve a medir su error y a elegir método por puerto).
"""
import datetime as dt, json, math, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
K = [1, 4, 7, 10, 15]
MIN_CASOS = 8          # con menos casos cerrados no se opina
R = lambda p: os.path.join(ROOT, p)


def leer(p, defecto=None):
    try:
        return json.load(open(R(p), encoding="utf-8"))
    except Exception:
        return defecto


def alturas_reales():
    a = leer("data/alturas.json", {}) or {}
    return {str(e["id"]): {f: v for f, v in e.get("serie", [])} for e in a.get("estaciones", [])}


def metodo_viejo(modelo, sid, real):
    """Proyección con modelo.json (la que usa la app en los puertos sin método nuevo), igual que app.js."""
    M = (modelo or {}).get("estaciones", {}).get(sid)
    s = real.get(sid)
    if not M or not M.get("w") or not s:
        return None
    t = max(s); h0 = s[t]; d = dt.date.fromisoformat(t)

    def cambio(i, desde, hasta):
        u = real.get(str(i), {})
        for off in range(3):
            a = u.get((d - dt.timedelta(days=desde + off)).isoformat()); b = u.get((d - dt.timedelta(days=hasta + off)).isoformat())
            if a is not None and b is not None:
                return a - b
        return None
    x = [cambio(e["id"], e["desde"], e["hasta"]) for e in M["entradas"]]
    if any(v is None for v in x):
        return None
    h7 = s.get((d - dt.timedelta(days=7)).isoformat())
    sube = h7 is not None and (h0 - h7) > modelo.get("sube_7d", 0.15) and M.get("err_sube")
    errs = M["err_sube"] if sube else M.get("err")
    pts = []
    for k in range(1, len(M["w"]) + 1):
        c = h0 + sum(w * v for w, v in zip(M["w"][k - 1], x)); e = errs[k - 1] if errs and errs[k - 1] is not None else None
        pts.append({"fecha": (d + dt.timedelta(days=k)).isoformat(), "central": round(c, 2),
                    "min": round(c - e, 2) if e is not None else None, "max": round(c + e, 2) if e is not None else None})
    return {"dato": t, "altura": h0, "puntos": pts}


def anotar(reg, est, proy, modelo, ctx, real):
    nuevos = 0
    for e in est:
        sid = str(e["id"])
        P = (proy or {}).get("estaciones", {}).get(sid); metodo = "arboles"
        ult = max(real.get(sid, {"": 0})) if real.get(sid) else None
        # igual que la app: la proyección nueva vale si es del último dato o de un día de diferencia
        if not P or not ult or abs((dt.date.fromisoformat(ult) - dt.date.fromisoformat(P["dato"])).days) > 1:
            P = metodo_viejo(modelo, sid, real); metodo = "lineal"
        if not P:
            continue
        lista = reg["vigia"].setdefault(sid, [])
        if any(x["dato"] == P["dato"] and x["metodo"] == metodo for x in lista):
            continue
        d0 = dt.date.fromisoformat(P["dato"]); pts = {}
        for p in P["puntos"]:
            k = (dt.date.fromisoformat(p["fecha"]) - d0).days
            if k in K:
                pts[str(k)] = {"fecha": p["fecha"], "central": p["central"], "min": p.get("min"), "max": p.get("max"), "real": None}
        lista.append({"dato": P["dato"], "altura": P["altura"], "metodo": metodo, "puntos": pts}); nuevos += 1
    for sid, f in ((ctx or {}).get("pronosticos") or {}).items():
        if not f.get("emitido") or not f.get("puntos"):
            continue
        lista = reg["ina"].setdefault(sid, [])
        if any(x["emitido"] == f["emitido"] for x in lista):
            continue
        h = real.get(sid, {}).get(f["emitido"])
        lista.append({"emitido": f["emitido"], "altura": h, "puntos": [
            {"fecha": p["fecha"], "central": p.get("central"), "min": p.get("min"), "max": p.get("max"), "real": None} for p in f["puntos"]]}); nuevos += 1
    return nuevos


def cerrar(reg, real):
    n = 0
    for sid, lista in reg["vigia"].items():
        for x in lista:
            for p in x["puntos"].values():
                if p["real"] is None and p["fecha"] in real.get(sid, {}):
                    p["real"] = real[sid][p["fecha"]]; n += 1
    for sid, lista in reg["ina"].items():
        for x in lista:
            for p in x["puntos"]:
                if p["real"] is None and p["fecha"] in real.get(sid, {}):
                    p["real"] = real[sid][p["fecha"]]; n += 1
    return n


def medida(errs):
    """errs: lista de (estimado - real) en metros -> casos, error típico y sesgo en cm."""
    if not errs:
        return None
    return {"casos": len(errs), "error_tipico_cm": round(100 * math.sqrt(sum(e * e for e in errs) / len(errs))),
            "sesgo_cm": round(100 * sum(errs) / len(errs))}


def resumir(reg, est):
    nombre = {str(e["id"]): e["nombre"] for e in est}; out = {}; avisos = []
    for sid, lista in reg["vigia"].items():
        actual = lista[-1]["metodo"] if lista else None
        fila = {"nombre": nombre.get(sid, sid), "metodo_actual": actual, "metodos": {}}
        for met in sorted({x["metodo"] for x in lista}):
            hz = {}
            for k in K:
                ev, e0, dentro, banda = [], [], 0, []
                for x in lista:
                    p = x["puntos"].get(str(k))
                    if x["metodo"] != met or not p or p["real"] is None:
                        continue
                    ev.append(p["central"] - p["real"]); e0.append(x["altura"] - p["real"])
                    if p["min"] is not None and p["max"] is not None:
                        dentro += p["min"] <= p["real"] <= p["max"]; banda.append((p["max"] - p["min"]) / 2)
                m = medida(ev)
                if not m:
                    continue
                m["dentro_de_la_banda"] = dentro; m["sin_cambio"] = medida(e0)
                m["banda_media_cm"] = round(100 * sum(banda) / len(banda)) if banda else None
                hz[str(k)] = m
                if met == actual and m["casos"] >= MIN_CASOS:
                    quien = f'{fila["nombre"]} a {k} días'
                    if m["banda_media_cm"] and m["error_tipico_cm"] > 1.5 * m["banda_media_cm"]:
                        avisos.append(f'{quien}: el error real ({m["error_tipico_cm"]} cm) supera bastante a la banda ({m["banda_media_cm"]} cm). La banda queda chica.')
                    if abs(m["sesgo_cm"]) > 0.6 * m["error_tipico_cm"] and abs(m["sesgo_cm"]) >= 5:
                        avisos.append(f'{quien}: se viene quedando {"corta" if m["sesgo_cm"] < 0 else "larga"} en promedio {abs(m["sesgo_cm"])} cm.')
                    if m["error_tipico_cm"] > m["sin_cambio"]["error_tipico_cm"] and m["error_tipico_cm"] >= 5:
                        avisos.append(f'{quien}: erra más ({m["error_tipico_cm"]} cm) que suponer que el río no cambia ({m["sin_cambio"]["error_tipico_cm"]} cm).')
            if hz:
                fila["metodos"][met] = hz
        # el INA, agrupado por cuántos días de anticipación tenía cada pronóstico
        ina = {"hasta_8_dias": [], "de_9_a_15_dias": []}
        for x in reg["ina"].get(sid, []):
            for p in x["puntos"]:
                if p["real"] is None or p.get("central") is None:
                    continue
                dias = (dt.date.fromisoformat(p["fecha"]) - dt.date.fromisoformat(x["emitido"])).days
                ina["hasta_8_dias" if dias <= 8 else "de_9_a_15_dias"].append(p["central"] - p["real"])
        fila["ina"] = {g: medida(v) for g, v in ina.items() if v}
        if fila["metodos"] or fila["ina"]:
            out[sid] = fila
    return out, avisos


def main():
    est = [e for e in leer("data/estaciones.json")["estaciones"] if not e.get("marea")]
    reg = leer("data/registro_proyeccion.json") or {"desde": dt.date.today().isoformat(), "vigia": {}, "ina": {}}
    real = alturas_reales()
    if not real:
        print("registro: sin alturas, no se anota nada", file=sys.stderr); return
    n = anotar(reg, est, leer("data/proyeccion.json"), leer("data/modelo.json"), leer("data/contexto.json"), real)
    c = cerrar(reg, real)
    if not n and not c and os.path.exists(R("data/registro_resumen.json")):
        print("registro: sin cambios", file=sys.stderr); return
    res, avisos = resumir(reg, est)
    reg["nota"] = "Registro interno. 'vigia': lo que estimó la Proyección Vigía con el dato de cada día, a 1, 4, 7, 10 y 15 días; 'ina': cada pronóstico del INA. 'real' se completa cuando el INA publica la altura de esa fecha. Alturas en metros."
    json.dump(reg, open(R("data/registro_proyeccion.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump({"actualizado": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "desde": reg["desde"],
               "nota": "Resumen del registro interno de la Proyección Vigía. Errores en centímetros: estimado menos real (sesgo negativo = se quedó corta). 'sin_cambio' es suponer que el río queda como estaba. Se separa por método: 'arboles' es el nuevo (desde el 25/12/2026) y 'lineal' el anterior. Los avisos son solo del método que hoy usa cada puerto, y con menos de %d casos por horizonte no se emiten." % MIN_CASOS,
               "avisos": avisos, "puertos": res}, open(R("data/registro_resumen.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"registro: {n} anotaciones nuevas, {c} cerradas, {len(avisos)} avisos", file=sys.stderr)


if __name__ == "__main__":
    main()
