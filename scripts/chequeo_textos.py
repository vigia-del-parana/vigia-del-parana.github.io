#!/usr/bin/env python3
"""Control de textos de Vigía del Paraná: ¿algún texto se pisa con otro o se sale de la pantalla?

Abre la app publicada como la ve un celular (360 y 412 px de ancho), para varias ciudades y
en cada pestaña, mide dónde quedó cada renglón de texto y avisa si dos se superponen o si
alguno queda fuera de la pantalla. Lo usa la tarea programada diaria.

Uso: python3 scripts/chequeo_textos.py [--url https://vigia-del-parana.github.io/]
Sale con código 0 si está todo bien y 1 si encontró algo (y lo lista).
"""
import argparse, json, sys
from playwright.sync_api import sync_playwright

CIUDADES = {30: "Santa Fe", 29: "Paraná", 34: "Rosario", 19: "Corrientes", 9: "Puerto Iguazú"}
ANCHOS = [360, 412]

MEDIR = r"""
() => {
  const vis = (el) => {
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false;
      if (e.tagName === 'DETAILS' && !e.open && e !== el) {
        // dentro de un plegable cerrado solo se ve el summary
        if (!el.closest('summary') || el.closest('details') !== e) return false;
      }
      if (e.classList && (e.classList.contains('leaflet-container'))) return false;
      if (s.position === 'fixed' || s.position === 'sticky') return false;   // barras fijas: el contenido pasa por debajo a propósito
    }
    return true;
  };
  const out = [];
  const W = innerWidth;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n, id = 0;
  while ((n = walker.nextNode())) {
    const t = n.nodeValue.replace(/\s+/g, ' ').trim();
    if (!t) continue;
    const el = n.parentElement;
    if (!el || ['SCRIPT', 'STYLE', 'TITLE', 'OPTION'].includes(el.tagName)) continue;
    if (el.closest('svg')) continue;          // los textos de gráficos se miden aparte, abajo
    if (!vis(el)) continue;
    const r = document.createRange(); r.selectNodeContents(n);
    for (const b of r.getClientRects()) {
      if (b.width < 1 || b.height < 1) continue;
      if (b.right <= 0 || b.left >= W + 200) continue;   // escondido a propósito fuera de pantalla (p. ej. «Ir al estado»)
      out.push({ id: id, t: t.slice(0, 50), x: b.left, y: b.top + scrollY, w: b.width, h: b.height });
    }
    id++;
  }
  // textos dibujados dentro de los gráficos (SVG)
  document.querySelectorAll('svg text').forEach((el) => {
    if (!vis(el)) return;
    const b = el.getBoundingClientRect(); const t = (el.textContent || '').trim();
    if (!t || b.width < 1 || b.right <= 0) return;
    out.push({ id: id++, t: t.slice(0, 50), x: b.left, y: b.top + scrollY, w: b.width, h: b.height });
  });
  const pisados = [];
  for (let i = 0; i < out.length; i++) for (let j = i + 1; j < out.length; j++) {
    const a = out[i], b = out[j];
    if (a.id === b.id) continue;
    // la caja de cada renglón incluye aire arriba y abajo de las letras: se mide el centro (70 %)
    const ay = a.y + a.h * 0.15, ah = a.h * 0.7, by = b.y + b.h * 0.15, bh = b.h * 0.7;
    const ox = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
    const oy = Math.min(ay + ah, by + bh) - Math.max(ay, by);
    if (ox > 1.5 && oy > 1.5) pisados.push([a.t, b.t]);
  }
  const afuera = out.filter((a) => a.x < -1 || a.x + a.w > W + 1).map((a) => a.t);
  const scroll = document.scrollingElement.scrollWidth > W + 1;
  return { textos: out.length, pisados, afuera, scroll };
}
"""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://vigia-del-parana.github.io/")
    args = ap.parse_args()
    base = args.url.split("#")[0]
    problemas = []
    revisadas = 0
    with sync_playwright() as p:
        b = p.chromium.launch()
        for ancho in ANCHOS:
            ctx = b.new_context(viewport={"width": ancho, "height": 800}, device_scale_factor=2,
                                is_mobile=True, has_touch=True, locale="es-AR",
                                service_workers="block")
            for cid, cnom in CIUDADES.items():
                pg = ctx.new_page()
                errores = []
                pg.on("pageerror", lambda e, errores=errores: errores.append(str(e)))
                pg.goto(f"{base}?chequeo={cid}#ciudad-{cid}", wait_until="networkidle", timeout=60000)
                pg.wait_for_timeout(1500)
                tabs = pg.query_selector_all("[role=tab]")
                vistas = [(None, "pantalla")] if not tabs else [(i, (t.inner_text() or f"pestaña {i+1}").strip()) for i, t in enumerate(tabs)]
                for i, nombre in vistas:
                    if i is not None:
                        pg.query_selector_all("[role=tab]")[i].click()
                        pg.wait_for_timeout(500)
                    r = pg.evaluate(MEDIR)
                    revisadas += 1
                    donde = f"{cnom}, {ancho} px, {nombre}"
                    for a, c in r["pisados"]:
                        problemas.append(f"{donde}: «{a}» se pisa con «{c}»")
                    for a in r["afuera"]:
                        problemas.append(f"{donde}: «{a}» se sale de la pantalla")
                    if r["scroll"]:
                        problemas.append(f"{donde}: la página se corre de costado (hay scroll horizontal)")
                for e in errores:
                    problemas.append(f"{cnom}, {ancho} px: error de la página: {e[:160]}")
                pg.close()
            ctx.close()
        b.close()
    vistos = []
    for x in problemas:
        if x not in vistos:
            vistos.append(x)
    print(json.dumps({"vistas_revisadas": revisadas, "problemas": len(vistos)}, ensure_ascii=False))
    for x in vistos:
        print("-", x)
    sys.exit(1 if vistos else 0)

if __name__ == "__main__":
    main()
