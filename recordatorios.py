"""
recordatorios.py - Envio automatico de recordatorios de Gastos fijos (sin Streamlit).

Se ejecuta una vez al dia (GitHub Actions, ver .github/workflows/recordatorios.yml) o a mano desde la
app (Gastos fijos > Recordatorios). Lee la misma base que la app.

Reglas (dias respecto a la fecha limite; solo gastos NO pagados con RC enviado):
  faltan 3 dias -> "Vence en 3 dias"          -> cajera
  falta 1 dia   -> "Vence manana"             -> cajera
  dia limite    -> "Vence HOY"                -> cajera
  1 dia tarde   -> "VENCIDO"                  -> cajera, con copia a Tesoreria
  3 dias tarde  -> "VENCIDO - escalamiento"   -> cajera, copia a Tesoreria y jefe
  despues       -> se repite cada N dias (GF_REPETIR_CADA, por defecto 2) hasta que se pague
Se envia UN correo por cajera con todos sus gastos. Cada (gasto, nivel) se envia una sola vez, asi que
si un dia no se ejecuta (festivo, fallo) el siguiente dia hace el "ponerse al dia" sin duplicar.
Tesoreria recibe ademas un resumen diario.

Variables de entorno: GF_DATABASE_URL, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM,
SMTP_TLS (starttls|ssl|none), TESORERIA_EMAIL, JEFE_EMAIL, APP_URL, GF_REPETIR_CADA,
GF_DIAS_ENVIO (0=lunes ... 6=domingo; por defecto 0,1,2,3,4), GF_REDIRECT (envia todo a un correo de prueba).
"""
import os
import sys
import smtplib
import datetime as dt
from dataclasses import dataclass, field
from email.message import EmailMessage
from html import escape
from zoneinfo import ZoneInfo

import pandas as pd

import gastos_fijos as gf

TZ = ZoneInfo("America/Bogota")

# (nivel, etiqueta, copia_tesoreria, copia_jefe)
NIVELES = {
    "T-3": ("Vence en 3 dias", False, False),
    "T-1": ("Vence manana", False, False),
    "T0": ("Vence HOY", False, False),
    "T+1": ("VENCIDO", True, False),
    "T+3": ("VENCIDO - escalamiento", True, True),
}
URGENCIA = ["T-3", "T-1", "T0", "T+1", "T+3"]


@dataclass
class Config:
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_tls: str = "starttls"
    tesoreria_email: str = ""
    jefe_email: str = ""
    app_url: str = ""
    repetir_cada: int = 2
    dias_envio: tuple = (0, 1, 2, 3, 4)
    redirect: str = ""

    @classmethod
    def from_dict(cls, d):
        g = lambda k, default="": str(d.get(k, default) or default).strip()  # noqa: E731
        dias = tuple(int(x) for x in g("GF_DIAS_ENVIO", "0,1,2,3,4").split(",") if x.strip() != "")
        return cls(smtp_host=g("SMTP_HOST"), smtp_port=int(g("SMTP_PORT", "587")),
                   smtp_user=g("SMTP_USER"), smtp_password=str(d.get("SMTP_PASSWORD", "") or ""),
                   smtp_from=g("SMTP_FROM") or g("SMTP_USER"), smtp_tls=g("SMTP_TLS", "starttls").lower(),
                   tesoreria_email=g("TESORERIA_EMAIL").lower(), jefe_email=g("JEFE_EMAIL").lower(),
                   app_url=g("APP_URL"), repetir_cada=max(1, int(g("GF_REPETIR_CADA", "2"))),
                   dias_envio=dias, redirect=g("GF_REDIRECT").lower())

    @classmethod
    def from_env(cls):
        return cls.from_dict(os.environ)

    def smtp_ok(self):
        return bool(self.smtp_host and self.smtp_from)


def hoy_bogota():
    return dt.datetime.now(TZ).date()


def es_dia_de_envio(fecha, cfg):
    """Solo dias habiles configurados y no festivos de Colombia (si el paquete `holidays` esta)."""
    if fecha.weekday() not in cfg.dias_envio:
        return False, "dia no configurado para envios"
    try:
        import holidays
        if fecha in holidays.country_holidays("CO", years=fecha.year):
            return False, "festivo en Colombia"
    except ImportError:
        pass
    return True, ""


# --------------------------------------------------------------------------
def nivel_de(dias_para_vencer, repetir_cada=2):
    """Nivel de aviso segun los dias que faltan (negativo = vencido). None si aun es pronto."""
    d = dias_para_vencer
    if d <= -3:
        k = (-d - 3) // repetir_cada
        return "T+3" if k == 0 else "R%d" % k
    if d <= -1:
        return "T+1"
    if d == 0:
        return "T0"
    if d <= 1:
        return "T-1"
    if d <= 3:
        return "T-3"
    return None


def _etiqueta(nivel):
    return NIVELES[nivel][0] if nivel in NIVELES else "VENCIDO - recordatorio"


def plan(con, cfg, fecha=None):
    """Calcula (sin enviar) que correos salen hoy. Devuelve dict con 'cajeras', 'resumen', 'sin_correo'."""
    fecha = fecha or hoy_bogota()
    df = gf.seguimiento(con, fecha=fecha)
    abiertos = df[df["estado"] == "RC enviado"].copy()
    sin_rc = df[(df["estado"] == "Programado") & (df["situacion"].isin(
        ["Vencido", "Vence hoy", "Por vencer (3 dias)"]))]
    enviados = gf.recordatorios_enviados(con)
    abiertos["dias"] = (pd.to_datetime(abiertos["fecha_limite"]) - pd.Timestamp(fecha)).dt.days
    abiertos["nivel"] = [nivel_de(int(d), cfg.repetir_cada) for d in abiertos["dias"]]
    abiertos = abiertos[abiertos["nivel"].notna()]
    nuevos = abiertos[[(i, n) not in enviados for i, n in zip(abiertos["id"], abiertos["nivel"])]]

    cajeras, sin_correo = {}, []
    for _, r in nuevos.iterrows():
        mail = (r["correo_cajera"] or "").strip().lower()
        if not mail:
            sin_correo.append(r)
            continue
        g = cajeras.setdefault(mail, {"nombre": r["cajera"], "items": [], "cc": set()})
        g["items"].append(r)
        n = r["nivel"]
        cc_t, cc_j = (NIVELES[n][1], NIVELES[n][2]) if n in NIVELES else (True, True)
        if cc_t and cfg.tesoreria_email:
            g["cc"].add(cfg.tesoreria_email)
        if cc_j and cfg.jefe_email:
            g["cc"].add(cfg.jefe_email)
    resumen = df[(df["estado"].isin(gf.ABIERTOS)) & (df["situacion"].isin(
        ["Vencido", "Vence hoy", "Por vencer (3 dias)"]))]
    return {"fecha": fecha, "cajeras": cajeras, "resumen": resumen, "sin_rc": sin_rc,
            "sin_correo": pd.DataFrame(sin_correo) if sin_correo else pd.DataFrame()}


# --------------------------------------------------------------------------
def _money(v):
    try:
        return "$ {:,.0f}".format(float(v)).replace(",", ".")
    except (TypeError, ValueError):
        return "-"


def _tabla_html(filas, con_nivel=True):
    th = "".join("<th style='padding:6px 10px;background:#1f3864;color:#fff;text-align:left'>%s</th>" % h
                 for h in (["Aviso"] if con_nivel else []) +
                 ["Centro de costo", "Servicio", "Operador", "Fecha limite", "Valor RC", "Estado", "Cajera"])
    trs = ""
    for r in filas:
        tds = []
        if con_nivel:
            n = r.get("nivel")
            col = "#c0392b" if n in ("T+1", "T+3") or str(n).startswith("R") else \
                  "#e67e22" if n == "T0" else "#b7950b"
            tds.append("<b style='color:%s'>%s</b>" % (col, escape(_etiqueta(n))))
        tds += [escape(str(r["centro_costo"] or "")), escape(str(r["servicio"] or "")),
                escape(str(r["operador"] or "")), escape(str(r["fecha_limite"])),
                _money(r["valor_rc"]), escape(str(r["estado"])), escape(str(r["cajera"] or ""))]
        trs += "<tr>" + "".join("<td style='padding:6px 10px;border-bottom:1px solid #ddd'>%s</td>" % t
                                for t in tds) + "</tr>"
    return "<table style='border-collapse:collapse;font-size:13px'><tr>%s</tr>%s</table>" % (th, trs)


def _pie(cfg):
    link = "<p>Registra el pago aqui: <a href='%s'>%s</a></p>" % (escape(cfg.app_url), escape(cfg.app_url)) \
        if cfg.app_url else "<p>Registra el pago en el modulo de Tesoreria (Gastos fijos &gt; Mis pagos).</p>"
    return link + "<p style='color:#888;font-size:12px'>Mensaje automatico de Tesoreria - Grupo Supre.</p>"


def correo_cajera(cfg, mail, g, fecha):
    items = sorted(g["items"], key=lambda r: (URGENCIA.index(r["nivel"]) if r["nivel"] in URGENCIA else 9, ),
                   reverse=True)
    venc = sum(1 for r in items if r["nivel"] in ("T+1", "T+3") or str(r["nivel"]).startswith("R"))
    asunto = "Gastos fijos: %d pago(s) por atender%s" % (len(items), " - %d VENCIDO(S)" % venc if venc else "")
    html = ("<p>Hola %s,</p><p>Estos gastos fijos estan pendientes de pago:</p>%s%s" %
            (escape(g["nombre"] or ""), _tabla_html([dict(r) for r in items]), _pie(cfg)))
    return _msg(cfg, [mail], sorted(g["cc"]), asunto, html)


def correo_resumen(cfg, p):
    r, sin_rc, sc = p["resumen"], p["sin_rc"], p["sin_correo"]
    if r.empty and sin_rc.empty and sc.empty:
        return None
    venc = int((r["situacion"] == "Vencido").sum()) if len(r) else 0
    asunto = "Resumen gastos fijos %s: %d vencido(s), %d por vencer" % (
        p["fecha"].isoformat(), venc, len(r) - venc)
    h = "<p>Resumen diario de gastos fijos pendientes (%s).</p>" % p["fecha"].isoformat()
    if len(r):
        h += "<h4>Sin pagar (vencidos, vencen hoy o en 3 dias)</h4>" + _tabla_html(
            [dict(x, nivel=None) for _, x in r.iterrows()], con_nivel=False)
    if len(sin_rc):
        h += "<h4>Con fecha cercana y SIN recibo de caja registrado</h4>" + _tabla_html(
            [dict(x) for _, x in sin_rc.iterrows()], con_nivel=False)
    if len(sc):
        h += ("<h4>Sin correo de cajera en el catalogo (no se pudo avisar)</h4>" +
              _tabla_html([dict(x) for _, x in sc.iterrows()], con_nivel=False))
    return _msg(cfg, [cfg.tesoreria_email], [], asunto, h + _pie(cfg))


def _msg(cfg, to, cc, asunto, html):
    m = EmailMessage()
    if cfg.redirect:   # modo prueba: todo a un solo buzon
        asunto = "[PRUEBA para %s] %s" % (", ".join(to + cc), asunto)
        to, cc = [cfg.redirect], []
    m["From"], m["To"], m["Subject"] = cfg.smtp_from, ", ".join(to), asunto
    if cc:
        m["Cc"] = ", ".join(cc)
    m.set_content("Este mensaje requiere un cliente de correo compatible con HTML.")
    m.add_alternative(html, subtype="html")
    return m


def enviar_smtp(cfg, mensajes):
    """Envia una lista de EmailMessage. Devuelve [(mensaje, error|None)] en el mismo orden."""
    res = []
    if not mensajes:
        return res
    if cfg.smtp_tls == "ssl":
        s = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=30)
    else:
        s = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30)
        if cfg.smtp_tls == "starttls":
            s.starttls()
    try:
        if cfg.smtp_user:
            s.login(cfg.smtp_user, cfg.smtp_password)
        for m in mensajes:
            try:
                s.send_message(m)
                res.append((m, None))
            except Exception as e:  # un fallo no debe impedir el resto
                res.append((m, "%s: %s" % (type(e).__name__, e)))
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return res


def ejecutar(con, cfg, fecha=None, enviar=True, forzar=False, sender=enviar_smtp):
    """Corre el proceso completo. Devuelve un dict con lo hecho (para log/pantalla)."""
    fecha = fecha or hoy_bogota()
    out = {"fecha": fecha, "enviados": [], "errores": [], "omitido": None}
    ok, motivo = es_dia_de_envio(fecha, cfg)
    if not ok and not forzar:
        out["omitido"] = motivo
        return out
    p = plan(con, cfg, fecha)
    out["plan"] = p
    if not enviar:
        return out
    if not cfg.smtp_ok():
        out["errores"].append("Falta configurar SMTP_HOST / SMTP_FROM.")
        return out
    msgs, meta = [], []
    for mail, g in p["cajeras"].items():
        msgs.append(correo_cajera(cfg, mail, g, fecha))
        meta.append(("cajera", mail, g))
    res_msg = correo_resumen(cfg, p) if cfg.tesoreria_email else None
    if res_msg is not None:
        msgs.append(res_msg)
        meta.append(("resumen", cfg.tesoreria_email, None))
    for (m, err), (tipo, mail, g) in zip(sender(cfg, msgs), meta):
        if err:
            out["errores"].append("%s <%s>: %s" % (tipo, mail, err))
            continue
        out["enviados"].append((tipo, mail, len(g["items"]) if g else None))
        if g and not cfg.redirect:   # solo se marca como enviado si salio al destinatario real
            for r in g["items"]:
                gf.registrar_recordatorio(con, int(r["id"]), r["nivel"], fecha,
                                          ", ".join([mail] + sorted(g["cc"])))
    return out


# --------------------------------------------------------------------------
def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Recordatorios de Gastos fijos")
    ap.add_argument("--dry-run", action="store_true", help="solo muestra lo que enviaria")
    ap.add_argument("--forzar", action="store_true", help="ignora dia habil/festivo")
    a = ap.parse_args(argv)
    url = os.environ.get("GF_DATABASE_URL", "")
    if not url:
        print("Falta GF_DATABASE_URL", file=sys.stderr)
        return 2
    con = gf.PGConn(url)
    gf.init_gf(con)
    cfg = Config.from_env()
    r = ejecutar(con, cfg, enviar=not a.dry_run, forzar=a.forzar)
    print("Fecha:", r["fecha"])
    if r["omitido"]:
        print("Omitido:", r["omitido"])
        return 0
    for mail, g in r["plan"]["cajeras"].items():
        print(" -> %s: %d gasto(s) [%s]" % (mail, len(g["items"]), ", ".join(sorted({i["nivel"] for i in g["items"]}))))
    for t, mail, n in r["enviados"]:
        print("ENVIADO", t, mail, n if n is not None else "")
    for e in r["errores"]:
        print("ERROR", e, file=sys.stderr)
    return 1 if r["errores"] else 0


if __name__ == "__main__":
    sys.exit(main())
