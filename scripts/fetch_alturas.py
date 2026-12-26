#!/usr/bin/env python3
"""Descarga las alturas diarias de todas las estaciones desde la API pública del INA
(Sistema de Información y Alerta Hidrológico, escalas de Prefectura Naval) y escribe
data/alturas.json. Corre dos veces por día desde GitHub Actions.

Fuente: https://alerta.ina.gob.ar/a5/  (endpoint getObservaciones)
"""
import json, sys, urllib.request, urllib.parse, datetime as dt, time, os

BASE = "https://alerta.ina.gob.ar/a5/getObservaciones"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIAS = 35

def fetch(serie_id, start, end, marea=False):
    q = urllib.parse.urlencode({"tipo": "puntual", "series_id": serie_id, "timestart": start,
                                "timeend": end, "format": "csvless", "no_id": "true"})
    req = urllib.request.Request(BASE + "?" + q, headers={"User-Agent": "VigiaDelParana/1.0 (app comunitaria; github.com)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        txt = r.read().decode("utf-8", "replace")
    serie = {}
    for line in txt.splitlines():
        parts = line.strip().split(",")
        if len(parts) < 3 or not parts[0][:4].isdigit():
            continue
        try:
            v = float(parts[2])
        except ValueError:
            continue
        # Los registros de las 03:00Z corresponden a las 00 h de Argentina
        fecha = (dt.datetime.fromisoformat(parts[0].replace("Z", "+00:00")) - dt.timedelta(hours=3)).date().isoformat()
        if marea and fecha in serie:
            serie[fecha] = max(serie[fecha], v)   # puertos con marea: la lectura más alta del día
        else:
            serie[fecha] = v
    return sorted(serie.items())

def estimar(sensor, serie):
    """Cuando el INA todavía no publicó la altura oficial, estima la de ahora con un sensor
    automático cercano (también del INA): último dato oficial + lo que cambió el sensor desde
<<<<<<< HEAD
    ese momento. Devuelve None si no se puede calcular con confianza."""
=======
    ese momento. Devuelve (base, estimado): "base" es lo que necesita el celular para pedirle la
    lectura al sensor al abrir la app; "estimado" es None si no se puede calcular con confianza."""
>>>>>>> main
    ult_fecha, ult_valor = serie[-1]
    base_t = dt.datetime.fromisoformat(ult_fecha + "T03:00:00+00:00")   # 00 h de Argentina
    ahora = dt.datetime.now(dt.timezone.utc)
    q = urllib.parse.urlencode({"tipo": "puntual", "series_id": sensor["serie_id"],
                                "timestart": (base_t - dt.timedelta(days=1)).date().isoformat(),
                                "timeend": (ahora + dt.timedelta(days=1)).date().isoformat(),
                                "format": "csvless", "no_id": "true"})
    req = urllib.request.Request(BASE + "?" + q, headers={"User-Agent": "VigiaDelParana/1.0 (app comunitaria; github.com)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        txt = r.read().decode("utf-8", "replace")
    obs = []
    for line in txt.splitlines():
        parts = line.strip().split(",")
        try:
            obs.append((dt.datetime.fromisoformat(parts[0].replace("Z", "+00:00")), float(parts[2])))
        except (ValueError, IndexError):
            continue
    if not obs:
<<<<<<< HEAD
        return None
    obs.sort()
    base = min(obs, key=lambda o: abs(o[0] - base_t))
    t, v = obs[-1]
    if abs(base[0] - base_t) > dt.timedelta(hours=3):     # el sensor no midió cerca del dato oficial
        return None
    if t - base_t < dt.timedelta(hours=6) or ahora - t > dt.timedelta(hours=12) or t > ahora + dt.timedelta(hours=1):
        return None
    cambio = round(v - base[1], 2)
    if abs(cambio) > 1.0:                                  # salto raro: mejor no estimar
        return None
    local = t - dt.timedelta(hours=3)
    return {"valor": round(ult_valor + cambio, 2), "cambio": cambio, "fecha": local.date().isoformat(),
=======
        return None, None
    obs.sort()
    # se usa la mediana de varias lecturas para que una lectura suelta mal tomada no mueva el número
    cerca = [o for o in obs if abs(o[0] - base_t) <= dt.timedelta(hours=3)]
    if not cerca:                                          # el sensor no midió cerca del dato oficial
        return None, None
    cerca.sort(key=lambda o: abs(o[0] - base_t))
    base = (base_t, sorted(o[1] for o in cerca[:3])[len(cerca[:3]) // 2])
    t = obs[-1][0]
    ult = [o[1] for o in obs[-3:]]
    v = sorted(ult)[len(ult) // 2]
    info = {"serie_id": sensor["serie_id"], "nombre": sensor["nombre"], "base_fecha": ult_fecha,
            "base_valor": ult_valor, "base_sensor": base[1]}
    if t - base_t < dt.timedelta(hours=6) or ahora - t > dt.timedelta(hours=12) or t > ahora + dt.timedelta(hours=1):
        return info, None
    cambio = round(v - base[1], 2)
    if abs(cambio) > 1.0:                                  # salto raro: mejor no estimar
        return info, None
    local = t - dt.timedelta(hours=3)
    return info, {"valor": round(ult_valor + cambio, 2), "cambio": cambio, "fecha": local.date().isoformat(),
>>>>>>> main
            "hora": local.strftime("%H:%M"), "base_fecha": ult_fecha, "base_valor": ult_valor,
            "sensor": sensor["nombre"]}

def main():
    est = json.load(open(os.path.join(ROOT, "data/estaciones.json"), encoding="utf-8"))["estaciones"]
    prev_path = os.path.join(ROOT, "data/alturas.json")
    prev = {}
    if os.path.exists(prev_path):
        try:
            prev = {e["id"]: e for e in json.load(open(prev_path, encoding="utf-8")).get("estaciones", [])}
        except Exception:
            prev = {}
    hoy = dt.date.today()
    start, end = (hoy - dt.timedelta(days=DIAS)).isoformat(), (hoy + dt.timedelta(days=1)).isoformat()
    out, fallos = [], []
    for e in est:
        try:
            serie = fetch(e["serie_id"], start, end, e.get("marea", False))
            if not serie:
                raise RuntimeError("sin datos")
            item = {"id": e["id"], "serie": serie, "ok": True}
            if e.get("sensor"):
                try:
<<<<<<< HEAD
                    est_ = estimar(e["sensor"], serie)
=======
                    info_, est_ = estimar(e["sensor"], serie)
                    if info_:
                        item["sensor"] = info_
>>>>>>> main
                    if est_:
                        item["estimado"] = est_
                except Exception as ex2:
                    print("  sensor", e["nombre"], "sin estimar:", ex2)
            out.append(item)
        except Exception as ex:
            fallos.append(f'{e["nombre"]}: {ex}')
            p = prev.get(e["id"])
            if p and p.get("serie"):
                out.append({"id": e["id"], "serie": p["serie"], "ok": False, "nota": "sin actualizar: " + str(ex)[:80]})
        time.sleep(0.4)
    doc = {"actualizado": dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).isoformat(timespec="minutes"),
           "fuente": "INA - Alerta Hidrológico Cuenca del Plata (alerta.ina.gob.ar), escalas de Prefectura Naval Argentina",
           "estaciones": out, "fallos": fallos}
    json.dump(doc, open(prev_path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"ok {len(out)} estaciones, {len(fallos)} fallos")
    for f in fallos:
        print("  -", f)
    if len(out) < len(est) // 2:
        sys.exit(1)

if __name__ == "__main__":
    main()
