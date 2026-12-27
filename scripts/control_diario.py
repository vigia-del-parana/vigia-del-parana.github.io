#!/usr/bin/env python3
"""Control diario de Vigía del Paraná: revisa todo el recorrido de los datos y dice qué hay que hacer.

No cambia ningún archivo ni inventa valores: solo mira. Lo corre la tarea programada de control.
Cada renglón que imprime empieza con una de estas palabras:

  OK        está bien
  ARREGLAR  se arregla solo lanzando una actualización; dice cuál (alturas, proyeccion, contexto, modelo)
  AVISO     hace falta que lo vea Melisa
  NOTA      no es una falla, pero conviene contarlo
  NO_PUDE   no se pudo hacer ese control (y por qué)

Qué revisa:
  1. que los archivos de datos estén sanos (puertos, zonas, alturas, contexto, proyección);
  2. alturas: dato oficial de hoy, número principal al día (oficial o estimado con sensor), saltos raros;
  3. que la altura cargada sea la misma que publica el INA (cuatro puertos de muestra);
  4. Proyección Vigía: calculada con el último dato, sin números absurdos, sin saltos de un día a otro;
  5. pronóstico del INA: fecha, si ya venció, si el río ya lo pasó, si el INA publicó una tabla más nueva;
  6. resumen, represas y noticias: antigüedad y contenido mínimo;
  7. tareas de GitHub: si fallaron o se saltearon turnos;
  8. que lo publicado sea igual a lo que está en el repositorio, y que la versión esté bien armada;
  9. la pantalla, como la ve un celular: número grande, fecha, proyección, pronóstico, noticias, sin errores.

Uso: python3 scripts/control_diario.py [--url https://vigia-del-parana.github.io/] [--sin-pantalla] [--sin-red]
Sale con 0 si no hay AVISO ni ARREGLAR, con 1 si hay algo.
"""
import argparse, datetime as dt, hashlib, json, os, random, re, subprocess, sys, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TZ = ZoneInfo("America/Argentina/Buenos_Aires")
REPO = "vigia-del-parana/vigia-del-parana.github.io"
INA = "https://alerta.ina.gob.ar/a5/getObservaciones"
TABLA_INA = "https://www.ina.gob.ar/archivos/alerta/TabProno_%s.pdf"
UA = {"User-Agent": "VigiaDelParana/1.0 (app comunitaria; github.com)"}
MUESTRA = {30: "Santa Fe", 29: "Paraná", 19: "Corrientes", 34: "Rosario"}
MIN_PUERTOS, MIN_ZONAS = 33, 41

AHORA = dt.datetime.now(TZ)
HOY = AHORA.date().isoformat()
salida = []


def di(nivel, texto, accion=None):
    salida.append((nivel, accion, texto))


def n(x, d=2):
    return ("%.*f" % (d, x)).replace(".", ",")


def dias(a, b):
    return (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days


def dm(f):
    return "%d/%d" % (int(f[8:10]), int(f[5:7]))


def horas_desde(iso):
    t = dt.datetime.fromisoformat(iso)
    if t.tzinfo is None:
        t = t.replace(tzinfo=TZ)
    return (AHORA - t).total_seconds() / 3600


def leer(nombre):
    with open(os.path.join(ROOT, nombre), encoding="utf-8") as f:
        return json.load(f)


def bajar(url, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def git(*args):
    return subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True).stdout


# ---------- 1. archivos sanos ----------
def archivos():
    D = {}
    for clave, nombre in [("est", "data/estaciones.json"), ("alt", "data/alturas.json"), ("ctx", "data/contexto.json"),
                          ("proy", "data/proyeccion.json"), ("mod", "data/modelo.json"), ("zon", "data/zonas.geojson"),
                          ("res", "data/registro_resumen.json")]:
        try:
            D[clave] = leer(nombre)
        except Exception as e:
            di("AVISO", "El archivo %s no se puede leer (%s). La app puede quedar sin esa parte." % (nombre, str(e)[:80]))
            D[clave] = None
    mal = []
    est = (D["est"] or {}).get("estaciones", [])
    ids = {e["id"] for e in est}
    if len(est) < MIN_PUERTOS:
        mal.append("la lista de puertos tiene %d (tenía %d)" % (len(est), MIN_PUERTOS))
    for e in est:
        if e.get("alerta") is not None and e.get("evac") is not None and not e["alerta"] < e["evac"]:
            mal.append("niveles oficiales de %s al revés" % e["nombre"])
    zon = (D["zon"] or {}).get("features", [])
    if len(zon) < MIN_ZONAS:
        mal.append("hay %d zonas (había %d)" % (len(zon), MIN_ZONAS))
    for z in zon:
        p = z.get("properties", {})
        u = p.get("umbrales")
        v = list(u.values()) if isinstance(u, dict) else u
        if not v or len(v) != 3 or not all(isinstance(x, (int, float)) for x in v) or not v[0] < v[1] < v[2]:
            mal.append("niveles de la zona «%s» mal cargados" % p.get("nombre"))
        if p.get("estacion") not in ids:
            mal.append("la zona «%s» apunta a un puerto que no existe" % p.get("nombre"))
        if not z.get("geometry"):
            mal.append("la zona «%s» no tiene dibujo" % p.get("nombre"))
    alt = (D["alt"] or {}).get("estaciones", [])
    sin = [e["id"] for e in alt if not e.get("serie")]
    if len(alt) < MIN_PUERTOS or sin:
        mal.append("alturas: %d puertos, %d sin mediciones" % (len(alt), len(sin)))
    if mal:
        di("AVISO", "Datos de base dañados: " + "; ".join(mal[:5]) + ".")
    else:
        di("OK", "Archivos sanos: %d puertos, %d zonas." % (len(est), len(zon)))
    D["nom"] = {e["id"]: e["nombre"] for e in est}
    return D


# ---------- 2. alturas ----------
def al_dia(e):
    """¿El número grande de este puerto está al día? (oficial de hoy, o estimado de hoy de menos de 8 h)"""
    uf = e["serie"][-1][0]
    if uf == HOY:
        return True
    es = e.get("estimado")
    if not es or es.get("fecha") != HOY or es.get("base_fecha") != uf:
        return False
    return horas_desde(es["fecha"] + "T" + es.get("hora", "00:00")[:5]) <= 8


def alturas(D):
    alt = D["alt"]
    if not alt:
        return
    E = [e for e in alt["estaciones"] if e.get("serie")]
    hoy = [e for e in E if e["serie"][-1][0] == HOY]
    sf = next((e for e in E if e["id"] == 30), None)
    con_sensor = [e for e in E if e.get("sensor")]
    viejos = [e for e in con_sensor if not al_dia(e)]
    D["sf"] = sf
    if sf:
        s = sf["serie"]
        cambio = (s[-1][1] - s[-2][1]) * 100 if len(s) > 1 else 0
        es = sf.get("estimado") if s[-1][0] != HOY and al_dia(sf) else None
        di("OK" if s[-1][0] == HOY or es else "NOTA",
           "Santa Fe: último dato oficial %s m del %s (%+d cm)%s. %d de %d puertos con el dato oficial de hoy."
           % (n(s[-1][1]), dm(s[-1][0]), round(cambio),
              "; la app muestra el estimado %s m (sensor de las %s)" % (n(es["valor"]), es["hora"]) if es else "",
              len(hoy), len(E)))
    if viejos:
        di("ARREGLAR", "Número principal desactualizado en: " + ", ".join(
            "%s (oficial del %s%s)" % (D["nom"].get(e["id"], e["id"]), dm(e["serie"][-1][0]),
                                        ", estimado de las %s del %s" % (e["estimado"]["hora"], dm(e["estimado"]["fecha"])) if e.get("estimado") else ", sin estimado")
            for e in viejos) + ".", "alturas")
    elif (not sf or sf["serie"][-1][0] != HOY or len(hoy) < 25) and AHORA.hour >= 8:
        di("ARREGLAR", "Falta el dato oficial de hoy en %d puertos; hay que volver a pedirlo al INA." % (len(E) - len(hoy)), "alturas")
    else:
        di("OK", "Número principal al día en los %d puertos con sensor." % len(con_sensor))
    if alt.get("actualizado") and horas_desde(alt["actualizado"]) > 4 and len(hoy) < len(E):
        di("ARREGLAR", "Las alturas no se actualizan hace %d horas." % horas_desde(alt["actualizado"]), "alturas")
    if alt.get("fallos"):
        di("NOTA", "El INA no respondió para %d puertos en la última actualización." % len(alt["fallos"]))
    atras = [e for e in E if dias(e["serie"][-1][0], HOY) >= 3]
    if len(atras) >= 5:
        di("AVISO", "%d puertos con dato oficial de 3 días o más: %s." % (len(atras), ", ".join(D["nom"].get(e["id"], str(e["id"])) for e in atras[:8])))
    raros = []
    for e in E:
        s = e["serie"]
        if len(s) < 8 or dias(s[-2][0], s[-1][0]) != 1:
            continue
        ult = abs(s[-1][1] - s[-2][1])
        antes = max(abs(s[i][1] - s[i - 1][1]) for i in range(1, len(s) - 1))
        if ult >= 0.40 and ult > 2 * antes:
            raros.append("%s cambió %d cm en un día" % (D["nom"].get(e["id"], e["id"]), round((s[-1][1] - s[-2][1]) * 100)))
        es = e.get("estimado")
        if es and abs(es["valor"] - s[-1][1]) >= 0.60:
            raros.append("el estimado de %s difiere %d cm del oficial" % (D["nom"].get(e["id"], e["id"]), round((es["valor"] - s[-1][1]) * 100)))
    if raros:
        di("AVISO", "Dato raro, puede ser un error de carga en la fuente o un sensor fallando: " + "; ".join(raros[:4]) + ".")


# ---------- 3. lo cargado contra el INA ----------
def contra_ina(D):
    alt = D["alt"]
    if not alt:
        return
    desde = (AHORA.date() - dt.timedelta(days=4)).isoformat()
    hasta = (AHORA.date() + dt.timedelta(days=1)).isoformat()
    dif, nuevos, fallos = [], [], 0
    for e in D["est"]["estaciones"]:
        if e["id"] not in MUESTRA:
            continue
        try:
            q = urllib.parse.urlencode({"tipo": "puntual", "series_id": e["serie_id"], "timestart": desde, "timeend": hasta})
            obs = json.loads(bajar(INA + "?" + q))
        except Exception:
            fallos += 1
            continue
        ina = {}
        for o in obs:
            f = (dt.datetime.fromisoformat(o["timestart"].replace("Z", "+00:00")) - dt.timedelta(hours=3)).date().isoformat()
            if o.get("valor") is not None:
                ina[f] = float(o["valor"])
        mia = dict(next(x for x in alt["estaciones"] if x["id"] == e["id"])["serie"])
        for f, v in sorted(ina.items()):
            if f in mia and abs(mia[f] - v) > 0.011:
                dif.append("%s el %s: la app tiene %s y el INA %s" % (e["nombre"], dm(f), n(mia[f]), n(v)))
            if f not in mia and f > max(mia):
                nuevos.append(e["nombre"])
    if fallos == len(MUESTRA):
        di("NO_PUDE", "El INA no respondió: no pude comparar las alturas cargadas con las suyas.")
        return
    if dif:
        di("ARREGLAR", "El INA corrigió un dato que la app tiene distinto: " + "; ".join(dif[:4]) + ".", "alturas")
    elif nuevos:
        di("ARREGLAR", "El INA ya tiene un dato más nuevo que la app en %s." % ", ".join(sorted(set(nuevos))), "alturas")
    else:
        di("OK", "Las alturas cargadas son las mismas que publica el INA (%s)." % ", ".join(MUESTRA.values()))


# ---------- 4. Proyección Vigía ----------
def proyeccion(D):
    proy, alt = D["proy"], D["alt"]
    if not proy or not alt:
        return
    ult = {str(e["id"]): e["serie"][-1] for e in alt["estaciones"] if e.get("serie")}
    D["series"] = {str(e["id"]): e["serie"] for e in alt["estaciones"] if e.get("serie")}
    P = proy.get("estaciones", {})
    atras, raros = [], []
    for k, p in P.items():
        if k not in ult:
            continue
        f, h = ult[k]
        nom = p.get("nombre", k)
        if p.get("dato") != f:
            atras.append((nom, p.get("dato"), f))
            continue
        pts = p.get("puntos") or []
        if abs((p.get("altura") or h) - h) > 0.011:
            raros.append("%s parte de %s m y el dato es %s m" % (nom, n(p["altura"]), n(h)))
        if len(pts) < 10:
            raros.append("%s tiene solo %d días" % (nom, len(pts)))
        for i, x in enumerate(pts):
            if x.get("central") is None or not (x["min"] <= x["central"] <= x["max"]):
                raros.append("%s: margen mal armado el %s" % (nom, dm(x["fecha"])))
                break
            if i and dias(pts[i - 1]["fecha"], x["fecha"]) != 1:
                raros.append("%s: faltan días" % nom)
                break
        serie = D["series"].get(k, [])
        paso = max([abs(serie[i][1] - serie[i - 1][1]) for i in range(1, len(serie))] or [0])   # mayor cambio diario del último mes
        rango = (max(x[1] for x in serie) - min(x[1] for x in serie)) if serie else 0
        if pts and abs(pts[0]["central"] - h) > max(0.35, 2 * paso):
            raros.append("%s: salta %d cm el primer día" % (nom, round((pts[0]["central"] - h) * 100)))
        if pts and abs(pts[-1]["central"] - h) > max(2.5, 1.5 * rango):
            raros.append("%s: cambia %s m en 15 días" % (nom, n(pts[-1]["central"] - h, 1)))
    if "30" not in P:
        raros.append("Santa Fe no está en la proyección")
    if atras:
        ej = next((a for a in atras if a[0] == "Santa Fe"), atras[0])
        di("ARREGLAR", "La Proyección Vigía está calculada con un dato viejo en %d puertos (%s: usa el del %s y ya está el del %s)."
           % (len(atras), ej[0], dm(ej[1]) if ej[1] else "?", dm(ej[2])), "proyeccion")
    if raros:
        di("AVISO", "Proyección Vigía con números raros: " + "; ".join(raros[:4]) + ".")
    sf = P.get("30")
    if sf and not atras and not raros:
        u = sf["puntos"][-1]
        di("OK", "Proyección Vigía calculada con el dato del %s en los %d puertos. Santa Fe: %s m (%s a %s) hacia el %s."
           % (dm(sf["dato"]), len(P), n(u["central"]), n(u["min"]), n(u["max"]), dm(u["fecha"])))
    # ¿cambió mucho respecto de la anterior?
    if sf:
        try:
            for c in git("log", "-12", "--format=%H", "--", "data/proyeccion.json").split()[1:]:
                vieja = json.loads(git("show", c + ":data/proyeccion.json"))["estaciones"].get("30")
                if vieja and vieja.get("dato") != sf.get("dato"):
                    v = {x["fecha"]: x["central"] for x in vieja["puntos"]}
                    comunes = [(x["fecha"], x["central"] - v[x["fecha"]]) for x in sf["puntos"] if x["fecha"] in v]
                    if comunes:
                        f, d = max(comunes, key=lambda t: abs(t[1]))
                        if abs(d) >= 0.35:
                            di("NOTA", "La Proyección Vigía de Santa Fe cambió %+d cm para el %s respecto de la calculada con el dato del %s."
                               % (round(d * 100), dm(f), dm(vieja["dato"])))
                    break
        except Exception:
            pass
    mod = D["mod"]
    fm = (mod or {}).get("generado") or (mod or {}).get("actualizado")
    if fm:
        try:
            d = dias(str(fm)[:10], HOY)
            if d > 9:
                di("ARREGLAR", "La calibración semanal de la Proyección Vigía tiene %d días (debería rehacerse los lunes)." % d, "modelo")
        except ValueError:
            pass
    res = D["res"]
    if res and res.get("actualizado") and horas_desde(res["actualizado"]) > 48:
        di("AVISO", "El registro interno de aciertos no se actualiza hace %d horas." % horas_desde(res["actualizado"]))


# ---------- 5. pronóstico del INA ----------
def pronostico(D, sin_red):
    ctx = D["ctx"]
    if not ctx:
        return
    pr = ctx.get("pronosticos") or {}
    if not pr:
        di("AVISO", "La app no tiene cargado ningún pronóstico del INA.")
        return
    emitidos = sorted({p.get("emitido") for p in pr.values() if p.get("emitido")})
    emitido = emitidos[-1] if emitidos else None
    if len(emitidos) > 1:
        di("AVISO", "Los pronósticos del INA cargados tienen fechas distintas según el puerto (%s)." % ", ".join(dm(x) for x in emitidos))
    ult = {str(e["id"]): e["serie"][-1] for e in (D["alt"] or {}).get("estaciones", []) if e.get("serie")}
    vencidos, pasados, mal = [], [], []
    for k, p in pr.items():
        nom = D["nom"].get(int(k), k) if k.isdigit() else k
        pts = p.get("puntos") or []
        if not pts:
            mal.append(nom)
            continue
        for x in pts:
            if not (x.get("min") is None or x.get("max") is None or x["min"] <= x["central"] <= x["max"]):
                mal.append(nom)
        if all(x["fecha"] < HOY for x in pts):
            vencidos.append(nom)
        prox = next((x for x in pts if x["fecha"] >= HOY), None)
        if prox and k in ult and prox.get("max") is not None and ult[k][1] > prox["max"] + 0.005:
            pasados.append("%s (%s m, y el INA daba hasta %s para el %s)" % (nom, n(ult[k][1]), n(prox["max"]), dm(prox["fecha"])))
    if mal:
        di("AVISO", "Pronóstico del INA mal cargado en: " + ", ".join(sorted(set(mal))) + ".")
    if vencidos:
        di("AVISO", "El pronóstico del INA que muestra la app ya venció (todas sus fechas pasaron) en: " + ", ".join(vencidos) + ".")
    nueva = None
    if emitido and not sin_red:
        visto = 0
        d = dt.date.fromisoformat(emitido) + dt.timedelta(days=1)
        while d <= AHORA.date():
            try:
                req = urllib.request.Request(TABLA_INA % d.strftime("%Y%m%d"), headers=UA, method="HEAD")
                with urllib.request.urlopen(req, timeout=20) as r:
                    visto += 1
                    if r.status == 200 and "pdf" in (r.headers.get("Content-Type") or "").lower():
                        nueva = d.isoformat()
            except urllib.error.HTTPError:
                visto += 1
            except Exception:
                pass
            d += dt.timedelta(days=1)
        if nueva:
            di("ARREGLAR", "El INA publicó una tabla de pronóstico nueva el %s (%s) y la app todavía muestra la del %s."
               % (dm(nueva), TABLA_INA % nueva.replace("-", ""), dm(emitido)), "contexto")
        elif not visto:
            di("NO_PUDE", "No llegué a la página del INA para ver si hay una tabla de pronóstico más nueva que la del %s. Revisalo a mano en %s (fechas del %s a hoy)."
               % (dm(emitido), TABLA_INA % "AAAAMMDD", dm((dt.date.fromisoformat(emitido) + dt.timedelta(days=1)).isoformat())))
    if emitido and not nueva:
        edad = dias(emitido, HOY)
        txt = "Pronóstico del INA cargado: emitido el %s (hace %d días)" % (dm(emitido), edad)
        if pasados:
            di("NOTA", txt + ". El río ya pasó lo que preveía en " + "; ".join(pasados[:3]) + ". No es una falla de la app: es el último que publicó el INA.")
        elif edad >= 8:
            di("NOTA", txt + ". El INA suele publicar uno nuevo cada semana.")
        else:
            di("OK", txt + ", sin tabla más nueva a la vista.")


# ---------- 6. resumen, represas y noticias ----------
def contexto(D):
    ctx = D["ctx"]
    if not ctx:
        return
    h = horas_desde(ctx["actualizado"]) if ctx.get("actualizado") else 999
    cerca = any(abs((AHORA.hour * 60 + AHORA.minute) - m) < 40 for m in (7 * 60 + 45, 19 * 60 + 45))
    mal = []
    if h > 16:
        if cerca:
            di("NOTA", "El resumen tiene %d horas, pero su tarea está por correr o corriendo ahora." % h)
        else:
            di("ARREGLAR", "El resumen, las represas y las noticias no se actualizan hace %d horas." % h, "contexto")
    if len(ctx.get("resumen") or "") < 80:
        mal.append("el resumen está vacío o muy corto")
    rep = ctx.get("represas") or []
    if len(rep) < 2 or any(not r.get("nombre") or not r.get("estado") for r in rep):
        mal.append("faltan datos de represas")
    not_ = ctx.get("noticias") or []
    fechas = sorted(x.get("fecha", "") for x in not_)
    if len(not_) < 3:
        mal.append("hay solo %d noticias" % len(not_))
    elif fechas[-1] > HOY:
        mal.append("hay una noticia con fecha futura (%s)" % fechas[-1])
    elif dias(fechas[-1], HOY) > 3:
        mal.append("la noticia más nueva es del %s" % dm(fechas[-1]))
    if any(not str(x.get("url", "")).startswith("http") or not x.get("titulo") for x in not_):
        mal.append("hay una noticia sin título o sin enlace")
    if len({x.get("url") for x in not_}) < len(not_):
        mal.append("hay noticias repetidas")
    if mal:
        di("AVISO", "Resumen y noticias: " + "; ".join(mal) + ".")
    elif h <= 16:
        di("OK", "Resumen, represas y noticias actualizados hace %d horas (%d noticias, la más nueva del %s)." % (h, len(not_), dm(fechas[-1])))


# ---------- 7. tareas de GitHub ----------
def github():
    def corridas(w):
        r = subprocess.run(["gh", "api", "repos/%s/actions/workflows/%s.yml/runs?per_page=30" % (REPO, w)], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout).strip()[:120])
        return json.loads(r.stdout)["workflow_runs"]
    try:
        fallas, lentas, turnos = [], [], {}
        for w, nombre, maxh in [("alturas", "alturas", 3), ("proyeccion", "Proyección Vigía", 5), ("modelo", "calibración semanal", None)]:
            rs = corridas(w)
            ult24 = [r for r in rs if horas_desde(r["created_at"].replace("Z", "+00:00")) <= 24]
            f = [r for r in ult24 if r["conclusion"] in ("failure", "timed_out", "startup_failure")]
            if f:
                fallas.append("%s falló %d de %d veces (corrida %s)" % (nombre, len(f), len(ult24), f[0]["id"]))
            for r in rs[:3]:
                if r["status"] != "completed" and horas_desde(r["created_at"].replace("Z", "+00:00")) > 0.75:
                    lentas.append("%s lleva %d min sin terminar" % (nombre, horas_desde(r["created_at"].replace("Z", "+00:00")) * 60))
            if maxh and rs:
                hs = [horas_desde(r["created_at"].replace("Z", "+00:00")) for r in rs if r["conclusion"] == "success"]
                turnos[nombre] = (min(hs) if hs else 999, len([r for r in ult24 if r["event"] == "schedule"]))
        if fallas:
            di("AVISO", "Tareas de GitHub con fallas en las últimas 24 horas: " + "; ".join(fallas) + ".")
        if lentas:
            di("AVISO", "Tarea de GitHub trabada: " + "; ".join(lentas) + ".")
        if not fallas and not lentas:
            di("OK", "Tareas de GitHub sin fallas en 24 horas. " + " ".join(
                "%s: última hace %s, %d turnos automáticos de 24." % (k[0].upper() + k[1:], "%d min" % (v[0] * 60) if v[0] < 1 else "%d h" % v[0], v[1]) for k, v in turnos.items()))
        for k, v in turnos.items():
            if v[1] < 6:
                di("NOTA", "GitHub salteó turnos de %s: corrió sola %d veces en 24 horas (debería ser cada hora)." % (k, v[1]))
    except Exception as e:
        di("NO_PUDE", "No pude leer las tareas de GitHub (%s)." % str(e)[:120])


# ---------- 8. lo publicado contra el repositorio ----------
def publicado(url):
    try:
        with open(os.path.join(ROOT, "app.js"), "rb") as a, open(os.path.join(ROOT, "app.css"), "rb") as c:
            h = hashlib.sha1(a.read() + c.read()).hexdigest()[:8]
        idx = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        sw = open(os.path.join(ROOT, "sw.js"), encoding="utf-8").read()
        v = set(re.findall(r'app\.(?:js|css)\?v=([0-9a-f]+)', idx)) | set(re.findall(r'var CACHE = "vigia-([^"]*)"', sw))
        if v != {h}:
            di("AVISO", "La versión de la app está mal armada (figura %s y debería ser %s): algunos celulares pueden seguir viendo la versión vieja." % (", ".join(sorted(v)), h))
    except Exception as e:
        di("NO_PUDE", "No pude revisar la versión de la app (%s)." % str(e)[:80])
    distintos, fallo = [], None
    for nombre in ["data/alturas.json", "data/proyeccion.json", "data/contexto.json", "data/zonas.geojson", "data/estaciones.json", "index.html", "app.js", "app.css", "sw.js"]:
        try:
            pub = bajar(url + nombre + "?x=%d" % random.randrange(10 ** 9))
        except Exception as e:
            fallo = str(e)[:100]
            break
        with open(os.path.join(ROOT, nombre), "rb") as f:
            if pub.strip() != f.read().strip():
                distintos.append(nombre)
    if fallo:
        di("NO_PUDE", "No pude abrir la página publicada para compararla con el repositorio (%s)." % fallo)
    elif distintos:
        di("AVISO", "PUBLICADO_DISTINTO: la página publicada todavía no tiene lo último en: " + ", ".join(distintos) + ". Esperá 90 segundos y volvé a correr; si sigue, avisá.")
    else:
        di("OK", "Lo publicado es igual al repositorio (datos y app).")


# ---------- 9. la pantalla ----------
def pantalla(url, D):
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        di("NO_PUDE", "No pude abrir la app como un celular (falta playwright).")
        return
    num = lambda t: float(re.search(r"-?\d+(?:,\d+)?", t).group().replace(",", ".")) if t and re.search(r"\d", t) else None
    problemas = []
    alt = {e["id"]: e for e in D["alt"]["estaciones"]} if D["alt"] else {}
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=os.environ.get("VIGIA_CHROMIUM") or None)
            ctx = b.new_context(viewport={"width": 360, "height": 800}, is_mobile=True, has_touch=True, locale="es-AR",
                                timezone_id="America/Argentina/Buenos_Aires", service_workers="block")
            for cid, nom in MUESTRA.items():
                pg = ctx.new_page()
                errores = []
                pg.on("pageerror", lambda e, errores=errores: errores.append(str(e)))
                pg.goto("%s?chequeo=%d#ciudad-%d" % (url, cid, cid), wait_until="networkidle", timeout=60000)
                pg.wait_for_timeout(2500)
                t = lambda sel: (pg.inner_text(sel) if pg.query_selector(sel) else "").strip()
                e = alt.get(cid)
                if e:
                    f, h = e["serie"][-1]
                    visto = num(t("#hNow"))
                    es = e.get("estimado")
                    if visto is None:
                        problemas.append("%s: el número grande está vacío" % nom)
                    elif f == HOY and abs(visto - h) > 0.006:
                        problemas.append("%s: el número grande dice %s y el dato oficial de hoy es %s" % (nom, n(visto), n(h)))
                    elif f != HOY and es and al_dia(e) and abs(visto - es["valor"]) > 0.15:
                        problemas.append("%s: el número grande dice %s y el estimado es %s" % (nom, n(visto), n(es["valor"])))
                    elif f != HOY and not (es and al_dia(e)) and abs(visto - h) > 0.15:
                        problemas.append("%s: el número grande dice %s y el último dato es %s" % (nom, n(visto), n(h)))
                if "No se pudieron cargar" in t("#fresh"):
                    problemas.append("%s: la app dice que no pudo cargar los datos" % nom)
                if D["proy"] and str(cid) in D["proy"]["estaciones"] and num(t("#tileVigiaVal")) is None:
                    problemas.append("%s: no se ve la Proyección Vigía en Inicio" % nom)
                fc = ((D["ctx"] or {}).get("pronosticos") or {}).get(str(cid))
                if fc and any(x["fecha"] >= HOY for x in fc.get("puntos", [])) and num(t("#tileInaVal")) is None:
                    problemas.append("%s: no se ve el pronóstico del INA en Inicio" % nom)
                if not t("#lvlName"):
                    problemas.append("%s: no se ve el nivel (Normal, Atención, Preparación o Salida)" % nom)
                if cid == 30:
                    tabs = pg.query_selector_all("[role=tab]")
                    if len(tabs) >= 4:
                        tabs[1].click(); pg.wait_for_timeout(600)
                        if not pg.query_selector("#chart svg, #chart canvas, svg#chart"):
                            problemas.append("Santa Fe: el gráfico está vacío")
                        tabs[3].click(); pg.wait_for_timeout(600)
                        if len(pg.query_selector_all("#news a")) < 3:
                            problemas.append("Noticias: se ven menos de 3")
                    else:
                        problemas.append("No aparecen las cuatro pestañas de abajo")
                for x in errores[:2]:
                    problemas.append("%s: error de la página: %s" % (nom, x[:140]))
                pg.close()
            b.close()
    except Exception as e:
        di("NO_PUDE", "No pude abrir la app como un celular (%s)." % str(e).splitlines()[0][:140])
        return
    if problemas:
        di("AVISO", "En la pantalla: " + "; ".join(problemas[:5]) + ".")
    else:
        di("OK", "La pantalla muestra bien el número grande, el nivel, la proyección, el pronóstico, el gráfico y las noticias (%s)." % ", ".join(MUESTRA.values()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://vigia-del-parana.github.io/")
    ap.add_argument("--sin-pantalla", action="store_true")
    ap.add_argument("--sin-red", action="store_true", help="no consulta al INA, GitHub ni la página publicada")
    a = ap.parse_args()
    url = a.url.split("#")[0].split("?")[0]
    if not url.endswith("/"):
        url += "/"
    D = archivos()
    todos = [("alturas", lambda: alturas(D))]
    if not a.sin_red:
        todos.append(("alturas contra el INA", lambda: contra_ina(D)))
    todos += [("proyección", lambda: proyeccion(D)), ("pronóstico del INA", lambda: pronostico(D, a.sin_red)), ("resumen y noticias", lambda: contexto(D))]
    if not a.sin_red:
        todos += [("tareas de GitHub", github), ("publicado", lambda: publicado(url))]
    if not a.sin_pantalla:
        todos.append(("pantalla", lambda: pantalla(url, D)))
    for nombre, f in todos:
        try:
            f()
        except Exception as e:
            di("NO_PUDE", "Falló el control de %s (%s: %s)." % (nombre, type(e).__name__, str(e)[:120]))
    print("Control de Vigía del Paraná, %s (hora argentina)" % AHORA.strftime("%d/%m/%Y %H:%M"))
    for nivel, accion, texto in salida:
        print("%s%s: %s" % (nivel, " " + accion if accion else "", texto))
    acciones = sorted({x[1] for x in salida if x[0] == "ARREGLAR"})
    print("RESUMEN: %d avisos, %d para arreglar (%s), %d notas, %d sin poder controlar."
          % (sum(x[0] == "AVISO" for x in salida), len(acciones), ", ".join(acciones) or "nada",
             sum(x[0] == "NOTA" for x in salida), sum(x[0] == "NO_PUDE" for x in salida)))
    sys.exit(1 if any(x[0] in ("AVISO", "ARREGLAR") for x in salida) else 0)


if __name__ == "__main__":
    main()
