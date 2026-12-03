"""
gf_ui.py - Interfaz Streamlit del modulo Gastos Fijos.
Roles:
  - cajera    : ve solo sus gastos, marca el pago y consulta su historial.
  - tesoreria : ve todo, hace seguimiento, corrige, administra catalogo y descarga el historico.

Login: define usuarios en .streamlit/secrets.toml (ver README). Sin secrets, la app corre en
MODO DEMO (se elige el rol manualmente) - no usar asi en produccion.
"""
import hmac
import datetime as dt
import pandas as pd
import streamlit as st

import gastos_fijos as gf
import recordatorios as rec

PAGS_TESORERIA = ["Tablero", "Seguimiento", "Historial", "Recordatorios", "Catalogo",
                  "Periodos y respaldo"]
PAGS_CAJERA = ["Mis pagos", "Mi historial"]

COLOR_SIT = {"Vencido": "#c0392b", "Vence hoy": "#e67e22", "Por vencer (3 dias)": "#f1c40f",
             "Al dia": "#27ae60", "Pagado a tiempo": "#2e75b6", "Pagado tarde": "#8e44ad"}


def money(v):
    try:
        return "$ {:,.0f}".format(float(v)).replace(",", ".")
    except (TypeError, ValueError):
        return "-"


# --------------------------------------------------------------------------
# Login
# --------------------------------------------------------------------------
def _usuarios_secrets():
    try:
        u = st.secrets.get("gf_usuarios")
        return {k: dict(v) for k, v in u.items()} if u else None
    except Exception:
        return None


def login(con):
    """Dibuja el acceso en la barra lateral y devuelve {rol, nombre, usuario} o None."""
    usuarios = _usuarios_secrets()
    if usuarios:
        if "gf_ctx" not in st.session_state:
            st.sidebar.markdown("**Ingreso - Gastos fijos**")
            email = st.sidebar.text_input("Correo", key="gf_email")
            pwd = st.sidebar.text_input("Clave", type="password", key="gf_pwd")
            if st.sidebar.button("Ingresar", use_container_width=True):
                u = usuarios.get(email.strip().lower())
                if u and hmac.compare_digest(str(u.get("password", "")), pwd):
                    st.session_state["gf_ctx"] = {"rol": u.get("rol", "cajera"),
                                                  "nombre": u.get("nombre", email),
                                                  "usuario": email.strip().lower()}
                    st.rerun()
                else:
                    st.sidebar.error("Correo o clave incorrectos.")
            return None
        ctx = st.session_state["gf_ctx"]
        st.sidebar.caption("Sesion: **%s** (%s)" % (ctx["nombre"], ctx["rol"]))
        if st.sidebar.button("Cerrar sesion", use_container_width=True):
            st.session_state.pop("gf_ctx", None)
            st.rerun()
        return ctx
    # ---- modo demo ----
    st.sidebar.warning("Modo demo: sin login. Configura gf_usuarios en secrets para produccion.")
    rol = st.sidebar.radio("Ver como", ["tesoreria", "cajera"], horizontal=True, key="gf_demo_rol")
    if rol == "tesoreria":
        return {"rol": "tesoreria", "nombre": "Tesoreria", "usuario": "tesoreria@supre.com.co"}
    cajeras = sorted({c for c in gf.listar_obligaciones(con)["cajera"].dropna() if c}) or ["(sin cajeras)"]
    nombre = st.sidebar.selectbox("Cajera", cajeras, key="gf_demo_cajera")
    return {"rol": "cajera", "nombre": nombre, "usuario": "demo-" + nombre}


def paginas(ctx):
    if not ctx:
        return ["Ingreso"]
    return PAGS_TESORERIA if ctx["rol"] == "tesoreria" else PAGS_CAJERA


# --------------------------------------------------------------------------
# Piezas reutilizables
# --------------------------------------------------------------------------
def _tabla(df, cols=None):
    """Tabla con formato; colorea la columna Situacion."""
    v = pd.DataFrame({
        "ID": df["id"], "Periodo": df["periodo"], "Centro de costo": df["centro_costo"],
        "Categoria": df["categoria"], "Servicio": df["servicio"], "Operador": df["operador"],
        "Cajera": df["cajera"], "Limite": df["fecha_limite"], "Valor RC": df["valor_rc"].map(money),
        "Estado": df["estado"], "Situacion": df["situacion"], "Dias retraso": df["dias_retraso"],
        "Fecha pago": df["fecha_pago"], "Valor pagado": df["valor_pagado"].map(
            lambda x: money(x) if pd.notna(x) else ""),
        "Medio": df["medio_pago"], "Soporte": df["soporte_url"], "Notas": df["notas"],
    })
    if cols:
        v = v[cols]

    def color(s):
        return ["color:white;background:%s" % COLOR_SIT.get(x, "#999") for x in s]
    st.dataframe(v.style.apply(color, subset=["Situacion"]) if "Situacion" in v.columns else v,
                 use_container_width=True, hide_index=True)


def _form_pago(con, ctx, fila, key):
    """Formulario para marcar el pago de una fila (dict/Series)."""
    with st.form("pago_" + key):
        c1, c2, c3 = st.columns(3)
        fecha = c1.date_input("Fecha de pago", value=gf.hoy(), max_value=gf.hoy())
        valor = c2.number_input("Valor pagado", min_value=0.0, step=1000.0,
                                value=float(fila["valor_rc"] or 0))
        medio = c3.selectbox("Medio de pago", gf.MEDIOS_PAGO)
        soporte = st.text_input("Enlace al soporte (opcional)",
                                help="Link de SharePoint/Gestion Documental, si ya lo cargaste.")
        notas = st.text_input("Notas (opcional)")
        if st.form_submit_button("Marcar como pagado", type="primary"):
            ok, msg = gf.registrar_pago(con, int(fila["id"]), fecha, valor, medio, soporte, notas,
                                        ctx["usuario"])
            (st.success if ok else st.error)(msg)
            if ok:
                st.rerun()


# --------------------------------------------------------------------------
# Cajera
# --------------------------------------------------------------------------
def _mis_pagos(con, ctx):
    st.title("Mis pagos pendientes")
    st.caption("Hola, **%s**. Marca cada gasto cuando lo pagues; Tesoreria lo ve al instante." %
               ctx["nombre"])
    df = gf.seguimiento(con, cajera=ctx["nombre"])
    pend = df[~df["estado"].isin(gf.CERRADOS)]
    c1, c2, c3 = st.columns(3)
    c1.metric("Pendientes", len(pend))
    c2.metric("Vencidos", int((pend["situacion"] == "Vencido").sum()))
    c3.metric("Valor pendiente", money(pend["valor_rc"].fillna(0).sum()))
    if pend.empty:
        st.success("No tienes pagos pendientes.")
        return
    _tabla(pend, ["ID", "Periodo", "Centro de costo", "Servicio", "Operador", "Limite",
                  "Valor RC", "Estado", "Situacion", "Dias retraso"])
    opts = {"#%d - %s / %s (%s)" % (r.id, r.centro_costo, r.servicio, r.fecha_limite): r.id
            for r in pend.itertuples()}
    sel = st.selectbox("Selecciona el gasto que pagaste", list(opts.keys()))
    fila = pend[pend["id"] == opts[sel]].iloc[0]
    if fila["estado"] == "Programado":
        st.info("Aun no se ha registrado el RC de este gasto. Si ya lo tienes, puedes pagarlo igual.")
    _form_pago(con, ctx, fila, "caj")


def _mi_historial(con, ctx):
    st.title("Mi historial")
    df = gf.seguimiento(con, cajera=ctx["nombre"])
    cerr = df[df["estado"].isin(gf.CERRADOS)]
    ind = gf.indicadores(df)
    c1, c2, c3 = st.columns(3)
    c1.metric("Pagos realizados", ind["pagados"])
    c2.metric("% a tiempo", "-" if ind["pct_a_tiempo"] is None else "%.0f%%" % ind["pct_a_tiempo"])
    c3.metric("Valor pagado", money(ind["valor_pagado"]))
    if cerr.empty:
        st.info("Aun no hay pagos registrados.")
    else:
        _tabla(cerr.sort_values("fecha_pago", ascending=False))


# --------------------------------------------------------------------------
# Tesoreria
# --------------------------------------------------------------------------
def _filtros(con, key, con_estado=True):
    pers = gf.periodos(con)
    cat = ["Todas"] + sorted({c for c in gf.listar_obligaciones(con)["categoria"].dropna() if c})
    caj = ["Todas"] + sorted({c for c in gf.listar_obligaciones(con)["cajera"].dropna() if c})
    cols = st.columns(4 if con_estado else 3)
    per = cols[0].selectbox("Periodo", ["Todos"] + pers, key=key + "p")
    ct = cols[1].selectbox("Categoria", cat, key=key + "c")
    cj = cols[2].selectbox("Cajera", caj, key=key + "j")
    es = cols[3].selectbox("Estado", ["Todos"] + gf.ESTADOS, key=key + "e") if con_estado else "Todos"
    return (None if per == "Todos" else per, None if cj == "Todas" else cj,
            None if ct == "Todas" else ct, None if es == "Todos" else es)


def _tablero(con):
    st.title("Gastos fijos - Tablero")
    per, cj, ct, _ = _filtros(con, "tb", con_estado=False)
    df = gf.seguimiento(con, periodo=per, cajera=cj, categoria=ct)
    if df.empty:
        st.info("Aun no hay datos. Carga el catalogo y genera un periodo en 'Catalogo' y 'Periodos y respaldo'.")
        return
    ind = gf.indicadores(df)
    c = st.columns(5)
    c[0].metric("Pagados", "%d de %d" % (ind["pagados"], ind["total"]))
    c[1].metric("Valor pagado", money(ind["valor_pagado"]))
    c[2].metric("% pagado a tiempo", "-" if ind["pct_a_tiempo"] is None else "%.0f%%" % ind["pct_a_tiempo"])
    c[3].metric("Vencidos", ind["vencidos"], help="Sin pagar y con fecha limite pasada")
    c[4].metric("Pendiente por pagar", money(ind["valor_pendiente"]))
    if ind["vencen_hoy"]:
        st.warning("%d gasto(s) vencen hoy." % ind["vencen_hoy"])

    st.subheader("Alertas: lo que requiere seguimiento")
    alerta = df[df["situacion"].isin(["Vencido", "Vence hoy", "Por vencer (3 dias)"])]
    if alerta.empty:
        st.success("Nada urgente.")
    else:
        _tabla(alerta.sort_values("fecha_limite"),
               ["ID", "Periodo", "Centro de costo", "Servicio", "Cajera", "Limite", "Valor RC",
                "Estado", "Situacion", "Dias retraso"])

    g1, g2 = st.columns(2)
    with g1:
        st.subheader("Cumplimiento por cajera")
        t = gf.cumplimiento_por(df, "cajera")
        if t.empty:
            st.caption("Sin pagos registrados.")
        else:
            st.bar_chart(t.set_index("cajera")["% a tiempo"])
            t["Valor pagado"] = t["Valor pagado"].map(money)
            st.dataframe(t, hide_index=True, use_container_width=True)
    with g2:
        st.subheader("Cumplimiento por categoria")
        t = gf.cumplimiento_por(df, "categoria")
        if t.empty:
            st.caption("Sin pagos registrados.")
        else:
            st.bar_chart(t.set_index("categoria")["% a tiempo"])
            t["Valor pagado"] = t["Valor pagado"].map(money)
            st.dataframe(t, hide_index=True, use_container_width=True)

    st.subheader("Evolucion mensual")
    todo = gf.seguimiento(con, cajera=cj, categoria=ct)
    m = gf.cumplimiento_por(todo, "periodo")
    if m.empty:
        st.caption("Sin pagos registrados.")
    else:
        st.bar_chart(m.set_index("periodo")["Valor pagado"])
        st.line_chart(m.set_index("periodo")["% a tiempo"])


def _seguimiento(con, ctx):
    st.title("Seguimiento de gastos fijos")
    per, cj, ct, es = _filtros(con, "sg")
    df = gf.seguimiento(con, periodo=per, cajera=cj, categoria=ct, estado=es)
    st.caption("%d registros" % len(df))
    if df.empty:
        st.info("No hay registros con esos filtros.")
        return
    _tabla(df)
    st.subheader("Gestionar un registro")
    opts = {"#%d - %s | %s | %s (%s)" % (r.id, r.periodo, r.centro_costo, r.servicio, r.estado): r.id
            for r in df.itertuples()}
    sel = st.selectbox("Registro", list(opts.keys()))
    pid = opts[sel]
    fila = df[df["id"] == pid].iloc[0]
    t1, t2, t3, t4 = st.tabs(["Registrar pago", "Registrar RC", "Corregir / estado", "Trazabilidad"])
    with t1:
        if fila["estado"] in gf.CERRADOS:
            st.info("Ya esta pagado el %s por %s." % (fila["fecha_pago"], money(fila["valor_pagado"])))
        else:
            _form_pago(con, ctx, fila, "tes")
    with t2:
        with st.form("rc"):
            c1, c2 = st.columns(2)
            f = c1.date_input("Fecha de recepcion del RC", value=gf.hoy())
            v = c2.number_input("Valor del RC", min_value=0.0, step=1000.0,
                                value=float(fila["valor_rc"] or 0))
            if st.form_submit_button("Guardar RC"):
                ok, msg = gf.registrar_rc(con, pid, f, v, ctx["usuario"])
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
    with t3:
        with st.form("edit"):
            c1, c2 = st.columns(2)
            lim = c1.date_input("Fecha limite", value=pd.to_datetime(fila["fecha_limite"]).date())
            vrc = c2.number_input("Valor RC", min_value=0.0, step=1000.0, value=float(fila["valor_rc"] or 0))
            sop = st.text_input("Enlace al soporte", value=fila["soporte_url"] or "")
            nt = st.text_input("Notas", value=fila["notas"] or "")
            if st.form_submit_button("Guardar cambios"):
                ok, msg = gf.editar_pago(con, pid, lim.isoformat(), vrc, sop, nt, ctx["usuario"])
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
        c1, c2 = st.columns([2, 1])
        nuevo = c1.selectbox("Cambiar estado a", gf.ESTADOS, index=gf.ESTADOS.index(fila["estado"]))
        motivo = c1.text_input("Motivo (queda en la trazabilidad)")
        if c2.button("Aplicar estado", use_container_width=True):
            ok, msg = gf.cambiar_estado(con, pid, nuevo, ctx["usuario"], motivo)
            (st.success if ok else st.error)(msg)
            if ok:
                st.rerun()
        st.caption("Volver a 'Programado' o 'RC enviado' borra la fecha y el valor del pago.")
    with t4:
        h = gf.historial_de(con, pid)
        if h:
            st.dataframe(pd.DataFrame(h)[["fecha", "usuario", "campo", "antes", "despues", "motivo"]],
                         hide_index=True, use_container_width=True)
        else:
            st.caption("Sin movimientos.")


def _historial(con):
    st.title("Historial de pagos")
    st.caption("Base historica de todo lo pagado: que, cuanto, cuando y si fue a tiempo.")
    per, cj, ct, _ = _filtros(con, "hi", con_estado=False)
    df = gf.seguimiento(con, periodo=per, cajera=cj, categoria=ct)
    cerr = df[df["estado"].isin(gf.CERRADOS)]
    if cerr.empty:
        st.info("Aun no hay pagos registrados.")
        return
    ind = gf.indicadores(cerr)
    c = st.columns(4)
    c[0].metric("Pagos", ind["pagados"])
    c[1].metric("Valor total pagado", money(ind["valor_pagado"]))
    c[2].metric("A tiempo", "%d (%.0f%%)" % (ind["pagados_a_tiempo"], ind["pct_a_tiempo"]))
    c[3].metric("Retraso promedio (tarde)", "%.1f dias" % ind["dias_retraso_prom"])
    _tabla(cerr.sort_values("fecha_pago", ascending=False))
    out = cerr[["periodo", "centro_costo", "categoria", "servicio", "operador", "contrato", "cajera",
                "fecha_limite", "fecha_pago", "valor_rc", "valor_pagado", "medio_pago", "situacion",
                "dias_retraso", "soporte_url", "notas"]]
    import io
    buf = io.BytesIO()
    out.to_excel(buf, index=False)
    st.download_button("Descargar historial (Excel)", buf.getvalue(),
                       file_name="historial_gastos_fijos.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _config_recordatorios():
    try:
        d = dict(st.secrets.get("gf_recordatorios") or {})
    except Exception:
        d = {}
    return rec.Config.from_dict(d)


def _recordatorios(con, ctx):
    st.title("Recordatorios automaticos")
    cfg = _config_recordatorios()
    st.caption("Cada dia habil (7:00 a. m., festivos de Colombia excluidos) se envia un correo por cajera con "
               "sus gastos: 3 dias antes, 1 dia antes, el dia limite, 1 dia tarde (copia a Tesoreria), "
               "3 dias tarde (copia a Tesoreria y jefe) y luego cada %d dias hasta que se pague. "
               "Tesoreria recibe ademas un resumen diario." % cfg.repetir_cada)
    if cfg.smtp_ok():
        st.success("Correo configurado (%s). Resumen a: %s" % (cfg.smtp_host, cfg.tesoreria_email or "sin definir"))
    else:
        st.warning("Falta configurar el correo (SMTP) en Secrets, seccion [gf_recordatorios]. "
                   "Mientras tanto solo puedes ver la vista previa.")
    hoy = rec.hoy_bogota()
    ok, motivo = rec.es_dia_de_envio(hoy, cfg)
    if not ok:
        st.info("Hoy (%s) no es dia de envio automatico: %s." % (hoy.isoformat(), motivo))
    p = rec.plan(con, cfg, hoy)
    st.subheader("Que se enviaria hoy")
    if not p["cajeras"]:
        st.success("No hay recordatorios nuevos por enviar.")
    for mail, g in p["cajeras"].items():
        st.markdown("**%s** &lt;%s&gt; - %d gasto(s)%s" % (
            g["nombre"], mail, len(g["items"]),
            " - con copia a " + ", ".join(sorted(g["cc"])) if g["cc"] else ""), unsafe_allow_html=True)
        st.dataframe(pd.DataFrame([{"Aviso": rec._etiqueta(r["nivel"]), "Centro de costo": r["centro_costo"],
                                    "Servicio": r["servicio"], "Limite": r["fecha_limite"],
                                    "Valor RC": money(r["valor_rc"])} for r in g["items"]]),
                     hide_index=True, use_container_width=True)
    if len(p["sin_correo"]):
        st.error("%d gasto(s) por avisar NO tienen correo de cajera en el catalogo." % len(p["sin_correo"]))
        st.dataframe(p["sin_correo"][["id", "centro_costo", "servicio", "cajera", "fecha_limite"]],
                     hide_index=True, use_container_width=True)
    if len(p["sin_rc"]):
        st.warning("%d gasto(s) cercanos o vencidos sin RC registrado (van en el resumen)." % len(p["sin_rc"]))
    st.subheader("Enviar ahora (manual)")
    prueba = st.text_input("Correo de prueba (opcional)",
                           help="Si lo llenas, TODO se envia solo a este correo y no se marca como enviado.")
    real = st.checkbox("Confirmo que quiero enviar los correos" + ("" if prueba else " a las cajeras reales"))
    if st.button("Enviar recordatorios", type="primary", disabled=not (real and cfg.smtp_ok())):
        cfg.redirect = prueba.strip().lower()
        r = rec.ejecutar(con, cfg, fecha=hoy, forzar=True)
        for t, mail, n in r["enviados"]:
            st.success("Enviado (%s): %s" % (t, mail))
        for e in r["errores"]:
            st.error(e)
        if not r["enviados"] and not r["errores"]:
            st.info("No habia nada nuevo por enviar.")
    st.subheader("Recordatorios enviados")
    h = gf.historial_recordatorios(con)
    if h.empty:
        st.caption("Aun no se ha enviado ninguno.")
    else:
        h.columns = ["Fecha", "Aviso", "Destinatarios", "Centro de costo", "Servicio", "Periodo"]
        st.dataframe(h, hide_index=True, use_container_width=True)


def _catalogo(con, ctx):
    st.title("Catalogo de gastos fijos")
    t1, t3, t2 = st.tabs(["Cargar desde Excel/CSV", "Correos de cajeras", "Listado y edicion"])
    with t1:
        st.caption("Sube la exportacion de tu lista de SharePoint (o la plantilla). Se leen CENTRO DE COSTO, BASE, "
                   "CATEGORIA, SERVICIO, OPERADOR, # CONTRATO, USUARIO ASIGNADO, US LEGALIZACION, US CAUSACION y "
                   "CORREO CAJERA (opcional). **Dia limite:** se usa la columna DIAS (dia del mes) y, si esta vacia, "
                   "el dia de la fecha en DIA. **ESTATUS 'Sin iniciar'** queda como obligacion inactiva. Los "
                   "espacios y las categorias escritas de varias formas se unifican. Si ya existe (centro de costo + "
                   "servicio + contrato + dia) se actualiza sin duplicar y se conservan los correos que ya completaste.")
        up = st.file_uploader("Archivo", type=["xlsx", "csv"], key="gf_cat_up")
        if up is not None:
            df, errs = gf.parse_catalogo(up.name, up.getvalue())
            for e in errs:
                st.error(e)
            validas = df[(df["servicio"] != "") & (df["dia_limite"].astype(str) != "")]
            c = st.columns(4)
            c[0].metric("Filas leidas", len(df))
            c[1].metric("Validas", len(validas))
            c[2].metric("Sin servicio o sin dia (se omiten)", len(df) - len(validas))
            c[3].metric("Inactivas (Sin iniciar)", int((validas["activo"] == 0).sum()))
            antes = df["categoria_original"].fillna("").map(lambda x: " ".join(str(x).split()).upper()).nunique()
            st.caption("Categorias: %d escrituras distintas -> %d tras unificar." % (antes, df["categoria"].nunique()))
            st.dataframe(df.drop(columns=["categoria_original"]).head(20), hide_index=True,
                         use_container_width=True)
            if not errs and st.button("Importar catalogo", type="primary"):
                n, a, r = gf.cargar_catalogo(con, df)
                st.success("%d nuevos, %d actualizados, %d omitidos (sin servicio o dia valido)." % (n, a, r))
    with t3:
        st.caption("Escribe el correo de cada cajera una sola vez; se aplica a todos sus gastos y es donde llegan "
                   "los recordatorios. El nombre debe ser igual al del usuario con el que ingresa.")
        cc = gf.correos_por_cajera(con)
        if cc.empty:
            st.info("Primero importa el catalogo.")
        else:
            ed = st.data_editor(cc.rename(columns={"cajera": "Cajera", "correo": "Correo",
                                                   "obligaciones": "Gastos activos"}),
                                disabled=["Cajera", "Gastos activos"], hide_index=True,
                                use_container_width=True, key="gf_ed_correos")
            if st.button("Guardar correos", type="primary"):
                for _, r in ed.iterrows():
                    gf.asignar_correo_cajera(con, r["Cajera"], r["Correo"] if pd.notna(r["Correo"]) else "")
                st.success("Correos guardados.")
                st.rerun()
    with t2:
        with st.form("rc"):
            c1, c2 = st.columns(2)
            f = c1.date_input("Fecha de recepcion del RC", value=gf.hoy())
            v = c2.number_input("Valor del RC", min_value=0.0, step=1000.0,
                                value=float(fila["valor_rc"] or 0))
            if st.form_submit_button("Guardar RC"):
                ok, msg = gf.registrar_rc(con, pid, f, v, ctx["usuario"])
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
    with t3:
        with st.form("edit"):
            c1, c2 = st.columns(2)
            lim = c1.date_input("Fecha limite", value=pd.to_datetime(fila["fecha_limite"]).date())
            vrc = c2.number_input("Valor RC", min_value=0.0, step=1000.0, value=float(fila["valor_rc"] or 0))
            sop = st.text_input("Enlace al soporte", value=fila["soporte_url"] or "")
            nt = st.text_input("Notas", value=fila["notas"] or "")
            if st.form_submit_button("Guardar cambios"):
                ok, msg = gf.editar_pago(con, pid, lim.isoformat(), vrc, sop, nt, ctx["usuario"])
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
        c1, c2 = st.columns([2, 1])
        nuevo = c1.selectbox("Cambiar estado a", gf.ESTADOS, index=gf.ESTADOS.index(fila["estado"]))
        motivo = c1.text_input("Motivo (queda en la trazabilidad)")
        if c2.button("Aplicar estado", use_container_width=True):
            ok, msg = gf.cambiar_estado(con, pid, nuevo, ctx["usuario"], motivo)
            (st.success if ok else st.error)(msg)
            if ok:
                st.rerun()
        st.caption("Volver a 'Programado' o 'RC enviado' borra la fecha y el valor del pago.")
    with t4:
        h = gf.historial_de(con, pid)
        if h:
            st.dataframe(pd.DataFrame(h)[["fecha", "usuario", "campo", "antes", "despues", "motivo"]],
                         hide_index=True, use_container_width=True)
        else:
            st.caption("Sin movimientos.")


def _historial(con):
    st.title("Historial de pagos")
    st.caption("Base historica de todo lo pagado: que, cuanto, cuando y si fue a tiempo.")
    per, cj, ct, _ = _filtros(con, "hi", con_estado=False)
    df = gf.seguimiento(con, periodo=per, cajera=cj, categoria=ct)
    cerr = df[df["estado"].isin(gf.CERRADOS)]
    if cerr.empty:
        st.info("Aun no hay pagos registrados.")
        return
    ind = gf.indicadores(cerr)
    c = st.columns(4)
    c[0].metric("Pagos", ind["pagados"])
    c[1].metric("Valor total pagado", money(ind["valor_pagado"]))
    c[2].metric("A tiempo", "%d (%.0f%%)" % (ind["pagados_a_tiempo"], ind["pct_a_tiempo"]))
    c[3].metric("Retraso promedio (tarde)", "%.1f dias" % ind["dias_retraso_prom"])
    _tabla(cerr.sort_values("fecha_pago", ascending=False))
    out = cerr[["periodo", "centro_costo", "categoria", "servicio", "operador", "contrato", "cajera",
                "fecha_limite", "fecha_pago", "valor_rc", "valor_pagado", "medio_pago", "situacion",
                "dias_retraso", "soporte_url", "notas"]]
    import io
    buf = io.BytesIO()
    out.to_excel(buf, index=False)
    st.download_button("Descargar historial (Excel)", buf.getvalue(),
                       file_name="historial_gastos_fijos.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _config_recordatorios():
    try:
        d = dict(st.secrets.get("gf_recordatorios") or {})
    except Exception:
        d = {}
    return rec.Config.from_dict(d)


def _recordatorios(con, ctx):
    st.title("Recordatorios automaticos")
    cfg = _config_recordatorios()
    st.caption("Cada dia habil (7:00 a. m., festivos de Colombia excluidos) se envia un correo por cajera con "
               "sus gastos: 3 dias antes, 1 dia antes, el dia limite, 1 dia tarde (copia a Tesoreria), "
               "3 dias tarde (copia a Tesoreria y jefe) y luego cada %d dias hasta que se pague. "
               "Tesoreria recibe ademas un resumen diario." % cfg.repetir_cada)
    if cfg.smtp_ok():
        st.success("Correo configurado (%s). Resumen a: %s" % (cfg.smtp_host, cfg.tesoreria_email or "sin definir"))
    else:
        st.warning("Falta configurar el correo (SMTP) en Secrets, seccion [gf_recordatorios]. "
                   "Mientras tanto solo puedes ver la vista previa.")
    hoy = rec.hoy_bogota()
    ok, motivo = rec.es_dia_de_envio(hoy, cfg)
    if not ok:
        st.info("Hoy (%s) no es dia de envio automatico: %s." % (hoy.isoformat(), motivo))
    p = rec.plan(con, cfg, hoy)
    st.subheader("Que se enviaria hoy")
    if not p["cajeras"]:
        st.success("No hay recordatorios nuevos por enviar.")
    for mail, g in p["cajeras"].items():
        st.markdown("**%s** &lt;%s&gt; - %d gasto(s)%s" % (
            g["nombre"], mail, len(g["items"]),
            " - con copia a " + ", ".join(sorted(g["cc"])) if g["cc"] else ""), unsafe_allow_html=True)
        st.dataframe(pd.DataFrame([{"Aviso": rec._etiqueta(r["nivel"]), "Centro de costo": r["centro_costo"],
                                    "Servicio": r["servicio"], "Limite": r["fecha_limite"],
                                    "Valor RC": money(r["valor_rc"])} for r in g["items"]]),
                     hide_index=True, use_container_width=True)
    if len(p["sin_correo"]):
        st.error("%d gasto(s) por avisar NO tienen correo de cajera en el catalogo." % len(p["sin_correo"]))
        st.dataframe(p["sin_correo"][["id", "centro_costo", "servicio", "cajera", "fecha_limite"]],
                     hide_index=True, use_container_width=True)
    if len(p["sin_rc"]):
        st.warning("%d gasto(s) cercanos o vencidos sin RC registrado (van en el resumen)." % len(p["sin_rc"]))
    st.subheader("Enviar ahora (manual)")
    prueba = st.text_input("Correo de prueba (opcional)",
                           help="Si lo llenas, TODO se envia solo a este correo y no se marca como enviado.")
    real = st.checkbox("Confirmo que quiero enviar los correos" + ("" if prueba else " a las cajeras reales"))
    if st.button("Enviar recordatorios", type="primary", disabled=not (real and cfg.smtp_ok())):
        cfg.redirect = prueba.strip().lower()
        r = rec.ejecutar(con, cfg, fecha=hoy, forzar=True)
        for t, mail, n in r["enviados"]:
            st.success("Enviado (%s): %s" % (t, mail))
        for e in r["errores"]:
            st.error(e)
        if not r["enviados"] and not r["errores"]:
            st.info("No habia nada nuevo por enviar.")
    st.subheader("Recordatorios enviados")
    h = gf.historial_recordatorios(con)
    if h.empty:
        st.caption("Aun no se ha enviado ninguno.")
    else:
        h.columns = ["Fecha", "Aviso", "Destinatarios", "Centro de costo", "Servicio", "Periodo"]
        st.dataframe(h, hide_index=True, use_container_width=True)


def _catalogo(con, ctx):
    st.title("Catalogo de gastos fijos")
    t1, t3, t2 = st.tabs(["Cargar desde Excel/CSV", "Correos de cajeras", "Listado y edicion"])
    with t1:
        st.caption("Sube la exportacion de tu lista de SharePoint. Se reconocen los encabezados: "
                   "CENTRO DE COSTO, BASE, CATEGORIA, SERVICIO, OPERADOR, # CONTRATO, DIA, "
                   "USUARIO ASIG..., CORREO CAJERA (para los recordatorios), US LEGALIZACION, US CAUSACION. Si ya existe (centro de costo + "
                   "servicio + contrato) se actualiza; no se duplica.")
        up = st.file_uploader("Archivo", type=["xlsx", "csv"], key="gf_cat_up")
        if up is not None:
            df, errs = gf.parse_catalogo(up.name, up.getvalue())
            for e in errs:
                st.error(e)
            st.dataframe(df.head(20), hide_index=True, use_container_width=True)
            if not errs and st.button("Importar catalogo", type="primary"):
                n, a, r = gf.cargar_catalogo(con, df)
                st.success("%d nuevos, %d actualizados, %d rechazados (sin servicio o dia valido)." % (n, a, r))
    with t2:
        cat = gf.listar_obligaciones(con)
        if cat.empty:
            st.info("Aun no hay obligaciones.")
        else:
            falta = cat[(cat["activo"] == 1) & (cat["correo_cajera"].fillna("") == "")]
            if len(falta):
                st.warning("%d obligacion(es) activas no tienen correo de cajera: no recibiran recordatorios."
                           % len(falta))
            st.dataframe(cat, hide_index=True, use_container_width=True)
        st.subheader("Agregar / editar")
        opts = {"(nueva)": None}
        for r in cat.itertuples():
            opts["#%d - %s / %s" % (r.id, r.centro_costo, r.servicio)] = r.id
        sel = st.selectbox("Obligacion", list(opts.keys()))
        oid = opts[sel]
        cur = cat[cat["id"] == oid].iloc[0] if oid else None

        def val(c, d=""):
            return d if cur is None or pd.isna(cur[c]) else cur[c]
        with st.form("obl"):
            c1, c2, c3 = st.columns(3)
            centro = c1.text_input("Centro de costo", val("centro_costo"))
            base = c2.text_input("Base", val("base"))
            categ = c3.text_input("Categoria", val("categoria"))
            c1, c2, c3 = st.columns(3)
            serv = c1.text_input("Servicio", val("servicio"))
            oper = c2.text_input("Operador", val("operador"))
            contr = c3.text_input("# Contrato", val("contrato"))
            c1, c2, c3 = st.columns(3)
            dia = c1.number_input("Dia limite de pago", 1, 31, int(val("dia_limite", 1)))
            vest = c2.number_input("Valor estimado", 0.0, step=1000.0, value=float(val("valor_estimado", 0.0)))
            caj = c3.text_input("Cajera responsable", val("cajera"),
                                help="Debe coincidir con el nombre del usuario de la cajera.")
            c1, c2, c3 = st.columns(3)
            cm = c1.text_input("Correo de la cajera", val("correo_cajera"),
                               help="A este correo llegan los recordatorios.")
            cc = c2.text_input("Correo causacion", val("correo_causacion"))
            cl = c3.text_input("Correo legalizacion", val("correo_legalizacion"))
            act = st.checkbox("Activa", bool(val("activo", 1)))
            if st.form_submit_button("Guardar", type="primary"):
                if not serv.strip():
                    st.error("El servicio es obligatorio.")
                else:
                    gf.guardar_obligacion(con, dict(
                        centro_costo=centro, base=base, categoria=categ, servicio=serv, operador=oper,
                        contrato=contr, dia_limite=dia, valor_estimado=vest, cajera=caj,
                        correo_cajera=cm, correo_causacion=cc, correo_legalizacion=cl, activo=int(act)), oid=oid)
                    st.success("Guardado.")
                    st.rerun()


def _periodos(con, ctx):
    st.title("Periodos y respaldo")
    st.subheader("Generar periodo")
    st.caption("Crea una fila de seguimiento por cada obligacion activa (estado Programado, con su "
               "fecha limite). Puedes ejecutarlo varias veces: no duplica.")
    h = gf.hoy()
    c1, c2 = st.columns([1, 1])
    per = c1.text_input("Periodo (AAAA-MM)", "%04d-%02d" % (h.year, h.month))
    if c2.button("Generar periodo", type="primary"):
        try:
            dt.datetime.strptime(per, "%Y-%m")
            n = gf.generar_periodo(con, per, ctx["usuario"])
            st.success("%d registros creados para %s." % (n, per))
        except ValueError:
            st.error("Formato invalido. Usa AAAA-MM, por ejemplo 2026-12.")
    st.divider()
    st.subheader("Respaldo del historico")
    if gf.es_externa(con):
        st.success("Almacenamiento: base externa (PostgreSQL). El historico es permanente. "
                   "El respaldo en Excel es opcional.")
    else:
        st.warning("Almacenamiento TEMPORAL (SQLite): en Streamlit Cloud se reinicia al dormir o "
                   "actualizar la app. Configura `gf_database_url` en Secrets o descarga el "
                   "respaldo con frecuencia.")
    st.download_button("Descargar respaldo (Excel)", gf.exportar_xlsx(con),
                       file_name="respaldo_gastos_fijos_%s.xlsx" % h.isoformat(),
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    up = st.file_uploader("Restaurar desde respaldo", type=["xlsx"], key="gf_restore")
    if up is not None and st.button("Restaurar (reemplaza lo actual)"):
        ok, msg = gf.restaurar_xlsx(con, up.getvalue())
        (st.success if ok else st.error)(msg)


# --------------------------------------------------------------------------
def render(con, ctx, pagina):
    if not ctx:
        st.title("Gastos fijos")
        st.info("Ingresa con tu correo y clave en la barra lateral.")
        return
    if ctx["rol"] == "tesoreria":
        if pagina == "Tablero":
            _tablero(con)
        elif pagina == "Seguimiento":
            _seguimiento(con, ctx)
        elif pagina == "Historial":
            _historial(con)
        elif pagina == "Recordatorios":
            _recordatorios(con, ctx)
        elif pagina == "Catalogo":
            _catalogo(con, ctx)
        else:
            _periodos(con, ctx)
    else:
        _mis_pagos(con, ctx) if pagina == "Mis pagos" else _mi_historial(con, ctx)
