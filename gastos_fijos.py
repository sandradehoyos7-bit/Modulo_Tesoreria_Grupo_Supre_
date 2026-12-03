"""
gastos_fijos.py - Logica de negocio del modulo Gastos Fijos (sin Streamlit).

Modelo:
  gf_obligacion : catalogo de gastos fijos (servicio, operador, contrato, dia limite, cajera...)
  gf_pago       : seguimiento, UNA fila por obligacion y periodo (AAAA-MM). Es la base historica.
  gf_historial  : trazabilidad de cada cambio (quien, cuando, que cambio).

Estados: Programado -> RC enviado -> Pagado -> Soporte cargado.
"Vencido" y "Pagado tarde" no se guardan: se calculan con la fecha limite.
"""
import io
import calendar
import datetime as dt
import pandas as pd

ESTADOS = ["Programado", "RC enviado", "Pagado", "Soporte cargado"]
ABIERTOS = ["Programado", "RC enviado"]
CERRADOS = ["Pagado", "Soporte cargado"]
MEDIOS_PAGO = ["Transferencia", "Caja", "Efectivo", "PSE", "Debito automatico"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS gf_obligacion (
    id {PK},
    centro_costo TEXT, base TEXT, categoria TEXT, servicio TEXT, operador TEXT,
    contrato TEXT, dia_limite INTEGER, valor_estimado {REAL} DEFAULT 0,
    cajera TEXT, correo_causacion TEXT, correo_legalizacion TEXT,
    activo INTEGER DEFAULT 1, correo_cajera TEXT
);
CREATE TABLE IF NOT EXISTS gf_pago (
    id {PK},
    obligacion_id INTEGER NOT NULL, periodo TEXT NOT NULL,
    fecha_rc TEXT, fecha_limite TEXT, valor_rc {REAL} DEFAULT 0, fecha_notificacion TEXT,
    estado TEXT DEFAULT 'Programado',
    fecha_pago TEXT, valor_pagado {REAL}, medio_pago TEXT, soporte_url TEXT, notas TEXT,
    actualizado_por TEXT, actualizado_en TEXT,
    UNIQUE (obligacion_id, periodo)
);
CREATE TABLE IF NOT EXISTS gf_config (
    clave TEXT PRIMARY KEY, valor TEXT
);
CREATE TABLE IF NOT EXISTS gf_recordatorio (
    id {PK},
    pago_id INTEGER NOT NULL, nivel TEXT NOT NULL, fecha TEXT, destinatarios TEXT,
    UNIQUE (pago_id, nivel)
);
CREATE TABLE IF NOT EXISTS gf_historial (
    id {PK},
    pago_id INTEGER, campo TEXT, antes TEXT, despues TEXT,
    usuario TEXT, fecha TEXT, motivo TEXT
);
"""

CAT_COLS = ["centro_costo", "base", "categoria", "servicio", "operador", "contrato",
            "dia_limite", "valor_estimado", "cajera", "correo_cajera", "correo_causacion",
            "correo_legalizacion"]

# alias aceptados al cargar el catalogo (encabezados de tu lista de SharePoint)
ALIAS = {
    "centro_costo": ["centro_costo", "centro de costo", "centro"],
    "base": ["base"],
    "categoria": ["categoria", "categoría"],
    "servicio": ["servicio"],
    "operador": ["operador"],
    "contrato": ["contrato", "# contrato", "no contrato", "numero_contrato"],
    "dia_limite": ["dia_limite", "dia", "día", "dia limite", "dia de pago"],
    "valor_estimado": ["valor_estimado", "valor", "valor estimado"],
    "cajera": ["cajera", "usuario asig...", "usuario asignado", "usuario_asignado", "usuario asig"],
    "correo_cajera": ["correo_cajera", "correo cajera", "email cajera", "correo usuario asignado",
                      "correo_usuario_asignado"],
    "correo_causacion": ["correo_causacion", "us causacion", "us causación", "us_causacion"],
    "correo_legalizacion": ["correo_legalizacion", "us legalizaci...", "us legalizacion",
                            "us legalización", "us_legalizacion"],
}


def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hoy():
    return dt.date.today()


def schema_sql(pg=False):
    return SCHEMA.replace("{PK}", "SERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT") \
                 .replace("{REAL}", "DOUBLE PRECISION" if pg else "REAL")


def _ensure_col(con, tabla, col, decl):
    """Migracion liviana: agrega la columna si la base ya existia sin ella."""
    if es_externa(con):
        con.execute("ALTER TABLE %s ADD COLUMN IF NOT EXISTS %s %s" % (tabla, col, decl))
    else:
        cols = [r[1] for r in con.execute("PRAGMA table_info(%s)" % tabla).fetchall()]
        if col not in cols:
            con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (tabla, col, decl))


def init_gf(con):
    con.executescript(schema_sql(es_externa(con)))
    _ensure_col(con, "gf_obligacion", "correo_cajera", "TEXT")
    _ensure_col(con, "gf_pago", "fecha_notificacion", "TEXT")
    con.commit()


# --------------------------------------------------------------------------
# Base externa (PostgreSQL / Supabase). Imita la parte de la API de sqlite3 que usa este modulo.
# --------------------------------------------------------------------------
TABLAS_SIN_ID = {"gf_config"}


class _Cur:
    def __init__(self, cur, lastrowid=None):
        self._cur, self.lastrowid, self.rowcount = cur, lastrowid, cur.rowcount
        self.description = cur.description

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur.fetchall())


class PGConn:
    """Conexion PostgreSQL con reconexion automatica y sintaxis '?' como en sqlite3."""

    def __init__(self, url):
        self.url = url
        self._c = None
        self._connect()

    def _connect(self):
        import psycopg2
        import psycopg2.extras
        self._c = psycopg2.connect(self.url, connect_timeout=10,
                                   cursor_factory=psycopg2.extras.DictCursor)

    def _run(self, fn):
        import psycopg2
        try:
            return fn()
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            try:
                self._c.rollback()
            except Exception:
                pass
            self._connect()          # conexion caida (el pooler cierra las inactivas): 1 reintento
            return fn()
        except Exception:
            try:
                self._c.rollback()
            except Exception:
                pass
            raise

    @staticmethod
    def _conv(sql):
        return sql.replace("%", "%%").replace("?", "%s")

    def execute(self, sql, params=()):
        sql = self._conv(sql)
        import re
        m = re.match(r"\s*INSERT\s+INTO\s+(\w+)", sql, re.I)
        # RETURNING id solo en tablas con columna id (gf_config usa 'clave' como llave)
        ins = bool(m) and m.group(1).lower() not in TABLAS_SIN_ID and "RETURNING" not in sql.upper()
        if ins:
            sql += " RETURNING id"

        def go():
            cur = self._c.cursor()
            cur.execute(sql, tuple(params))
            return _Cur(cur, cur.fetchone()[0] if ins else None)
        return self._run(go)

    def executemany(self, sql, rows):
        sql = self._conv(sql)

        def go():
            cur = self._c.cursor()
            cur.executemany(sql, list(rows))
            return _Cur(cur)
        return self._run(go)

    def executescript(self, script):
        for stmt in [x.strip() for x in script.split(";") if x.strip()]:
            self.execute(stmt)
        self.commit()

    def commit(self):
        self._run(lambda: self._c.commit())

    def resync_ids(self, tablas):
        """Tras insertar ids explicitos (restaurar respaldo) alinea las secuencias SERIAL."""
        for t in tablas:
            self.execute("SELECT setval(pg_get_serial_sequence('%s','id'),"
                         " COALESCE((SELECT MAX(id) FROM %s),0)+1, false)" % (t, t))
        self.commit()


def es_externa(con):
    return isinstance(con, PGConn)


def conectar(url, fallback):
    """Postgres si hay URL; si no, la conexion SQLite que se pase (almacenamiento temporal)."""
    return PGConn(url) if url else fallback


def _df(con, sql, params=()):
    cur = con.execute(sql, params)
    cols = [d[0] for d in cur.description]
    rows = [tuple(r) for r in cur.fetchall()]
    return pd.DataFrame(rows, columns=cols) if rows else pd.DataFrame(columns=cols)


def _s(v):
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def _f(v):
    try:
        if v is None or v == "":
            return 0.0
        if isinstance(v, str):
            v = v.replace("$", "").replace(" ", "")
            if "," in v and "." in v:
                v = v.replace(".", "").replace(",", ".")
            elif "," in v:
                v = v.replace(",", ".")
        return float(v)
    except (ValueError, TypeError):
        return 0.0


# --------------------------------------------------------------------------
# Historial
# --------------------------------------------------------------------------
def log(con, pago_id, campo, antes, despues, usuario, motivo=""):
    con.execute("INSERT INTO gf_historial (pago_id, campo, antes, despues, usuario, fecha, motivo)"
                " VALUES (?,?,?,?,?,?,?)",
                (pago_id, campo, _s(antes), _s(despues), usuario, now(), motivo))


def historial_de(con, pago_id):
    return [dict(r) for r in con.execute(
        "SELECT * FROM gf_historial WHERE pago_id=? ORDER BY id DESC", (pago_id,)).fetchall()]


# --------------------------------------------------------------------------
# Catalogo
# --------------------------------------------------------------------------
def listar_obligaciones(con, solo_activas=False):
    sql = "SELECT * FROM gf_obligacion" + (" WHERE activo=1" if solo_activas else "") + \
          " ORDER BY categoria, centro_costo, servicio"
    return _df(con, sql)


def guardar_obligacion(con, datos, oid=None):
    vals = [_s(datos.get("centro_costo")), _s(datos.get("base")), _s(datos.get("categoria")),
            _s(datos.get("servicio")), _s(datos.get("operador")), _s(datos.get("contrato")),
            int(datos.get("dia_limite") or 1), _f(datos.get("valor_estimado")),
            _s(datos.get("cajera")), _s(datos.get("correo_causacion")),
            _s(datos.get("correo_legalizacion")), 1 if datos.get("activo", 1) else 0,
            _s(datos.get("correo_cajera")).lower()]
    if oid:
        con.execute("UPDATE gf_obligacion SET centro_costo=?, base=?, categoria=?, servicio=?,"
                    " operador=?, contrato=?, dia_limite=?, valor_estimado=?, cajera=?,"
                    " correo_causacion=?, correo_legalizacion=?, activo=?, correo_cajera=? WHERE id=?",
                    vals + [oid])
    else:
        cur = con.execute("INSERT INTO gf_obligacion (centro_costo, base, categoria, servicio, operador,"
                    " contrato, dia_limite, valor_estimado, cajera, correo_causacion,"
                    " correo_legalizacion, activo, correo_cajera) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", vals)
        oid = cur.lastrowid
    con.commit()
    return oid


def _llave_obl(centro, servicio, contrato, dia=""):
    """Identifica una obligacion. Incluye el dia: un mismo servicio puede pagarse 2 veces al mes."""
    return "|".join(_s(x).upper() for x in (centro, servicio, contrato, dia))


def _espacios(v):
    return " ".join(_s(v).split())


def _sin_tildes(t):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


def normalizar_categoria(v):
    """Unifica variantes de escritura (espacios, mayusculas, errores) para que el tablero no las separe."""
    c = _espacios(v).upper()
    base = _sin_tildes(c)
    if not base or all(ch.isdigit() or not ch.isalnum() for ch in base):
        return "SIN CATEGORIA"
    if base.startswith("OBLIGACION"):          # OBLIGACION/ES FINANCIERA/S, FIANCIERAS, ... CREDITOS
        return "OBLIGACIONES FINANCIERAS CREDITOS"
    return c


def _dia_de(v):
    """Dia del mes (1-31) desde un numero ('04', 11.0) o una fecha ('2026-10-11 00:00:00', '11/10/2026')."""
    t = _s(v)
    if not t:
        return 0
    try:
        d = int(float(t))
        return d if 1 <= d <= 31 else 0
    except ValueError:
        pass
    try:
        if len(t) >= 10 and t[4] == "-":       # ISO AAAA-MM-DD: sin ambiguedad
            return pd.to_datetime(t[:10]).day
        return pd.to_datetime(t, dayfirst=True).day
    except Exception:
        return 0


def parse_catalogo(filename, raw):
    """Lee .xlsx/.csv con los encabezados de la lista de SharePoint. Devuelve (DataFrame, errores).
    Dia de notificacion a la cajera: usa la columna DIAS (numero del mes) y, si falta, el dia de la fecha en DIA.
    ESTATUS 'Sin iniciar' deja la obligacion inactiva. Textos y categorias se normalizan."""
    if filename.lower().endswith(".csv"):
        try:
            df = pd.read_csv(io.BytesIO(raw), dtype=str, sep=None, engine="python",
                             encoding="utf-8-sig")
        except UnicodeDecodeError:
            df = pd.read_csv(io.BytesIO(raw), dtype=str, sep=None, engine="python", encoding="latin-1")
    else:
        df = pd.read_excel(io.BytesIO(raw), dtype=str)
    cols = {str(c).strip().lower(): c for c in df.columns}
    out = pd.DataFrame(index=df.index)
    for dest, alias in ALIAS.items():
        src = next((cols[a] for a in alias if a in cols), None)
        out[dest] = df[src] if src is not None else ""
    if "dias" in cols:      # DIAS manda; DIA (fecha) solo cuando DIAS viene vacio
        base = out["dia_limite"]
        out["dia_limite"] = [(_dia_de(a) or _dia_de(b) or "") for a, b in zip(df[cols["dias"]], base)]
    out["categoria_original"] = out["categoria"]
    out["categoria"] = [normalizar_categoria(x) for x in out["categoria"]]
    for c in ("centro_costo", "base", "servicio", "operador", "contrato", "cajera"):
        out[c] = [_espacios(x) for x in out[c]]
    est = df[cols["estatus"]] if "estatus" in cols else pd.Series([""] * len(df), index=df.index)
    out["activo"] = [0 if _espacios(e).lower() == "sin iniciar" else 1 for e in est]
    errores = []
    if all(_s(x) == "" for x in out["servicio"]):
        errores.append("No se encontro la columna SERVICIO.")
    if all(_s(x) == "" for x in out["dia_limite"]):
        errores.append("No se encontro el dia de notificacion (columna DIAS o DIA).")
    return out, errores


def cargar_catalogo(con, df):
    """Upsert por centro de costo + servicio + contrato + dia. Devuelve (nuevas, actualizadas, rechazadas)."""
    existentes = {_llave_obl(r["centro_costo"], r["servicio"], r["contrato"], r["dia_limite"]): r["id"]
                  for r in con.execute("SELECT id, centro_costo, servicio, contrato, dia_limite"
                                       " FROM gf_obligacion").fetchall()}
    nuevas = act = rech = 0
    for _, r in df.iterrows():
        d = {c: r[c] for c in CAT_COLS}
        d["activo"] = int(r["activo"]) if "activo" in df.columns else 1
        dia = _dia_de(d["dia_limite"])
        if not _s(d["servicio"]) or not (1 <= dia <= 31):
            rech += 1
            continue
        d["dia_limite"] = dia
        k = _llave_obl(d["centro_costo"], d["servicio"], d["contrato"], dia)
        if k in existentes:
            ex = con.execute("SELECT correo_cajera, valor_estimado FROM gf_obligacion WHERE id=?",
                             (existentes[k],)).fetchone()
            if not _s(d["correo_cajera"]):      # reimportar no debe borrar lo ya completado en la app
                d["correo_cajera"] = ex[0]
            if not _f(d["valor_estimado"]):
                d["valor_estimado"] = ex[1]
            guardar_obligacion(con, d, oid=existentes[k])
            act += 1
        else:
            existentes[k] = guardar_obligacion(con, d)
            nuevas += 1
    return nuevas, act, rech


def correos_por_cajera(con):
    """Cajeras del catalogo con su correo (el mas comun) y cuantas obligaciones activas tienen."""
    return _df(con, "SELECT cajera, MAX(correo_cajera) AS correo, COUNT(*) AS obligaciones"
                    " FROM gf_obligacion WHERE activo=1 AND cajera IS NOT NULL AND cajera<>''"
                    " GROUP BY cajera ORDER BY cajera")


def asignar_correo_cajera(con, cajera, correo):
    con.execute("UPDATE gf_obligacion SET correo_cajera=? WHERE cajera=?", (_s(correo).lower(), cajera))
    con.commit()


# --------------------------------------------------------------------------
# Periodos
# --------------------------------------------------------------------------
PLAZO_DEFECTO = 2


def get_config(con, clave, defecto=None):
    r = con.execute("SELECT valor FROM gf_config WHERE clave=?", (clave,)).fetchone()
    return r[0] if r else defecto


def set_config(con, clave, valor):
    if con.execute("SELECT 1 FROM gf_config WHERE clave=?", (clave,)).fetchone():
        con.execute("UPDATE gf_config SET valor=? WHERE clave=?", (str(valor), clave))
    else:
        con.execute("INSERT INTO gf_config (clave, valor) VALUES (?,?)", (clave, str(valor)))
    con.commit()


def plazo_pago(con):
    """Dias que tiene la cajera para pagar, contados desde el dia de notificacion."""
    try:
        return max(0, int(get_config(con, "plazo_pago_dias", PLAZO_DEFECTO)))
    except (TypeError, ValueError):
        return PLAZO_DEFECTO


def fecha_notificacion_periodo(periodo, dia):
    y, m = int(periodo[:4]), int(periodo[5:7])
    ult = calendar.monthrange(y, m)[1]
    return dt.date(y, m, min(int(dia), ult))


def fecha_limite_periodo(periodo, dia, plazo=0):
    """Fecha limite = dia de notificacion del periodo + plazo de pago (dias calendario)."""
    return (fecha_notificacion_periodo(periodo, dia) + dt.timedelta(days=int(plazo))).isoformat()


def generar_periodo(con, periodo, usuario):
    """Crea una fila de seguimiento por cada obligacion activa que aun no la tenga. Idempotente."""
    creadas, plazo = 0, plazo_pago(con)
    for o in con.execute("SELECT * FROM gf_obligacion WHERE activo=1").fetchall():
        ya = con.execute("SELECT 1 FROM gf_pago WHERE obligacion_id=? AND periodo=?",
                         (o["id"], periodo)).fetchone()
        if ya:
            continue
        cur = con.execute(
            "INSERT INTO gf_pago (obligacion_id, periodo, fecha_notificacion, fecha_limite, valor_rc,"
            " estado, actualizado_por, actualizado_en) VALUES (?,?,?,?,?,?,?,?)",
            (o["id"], periodo, fecha_notificacion_periodo(periodo, o["dia_limite"]).isoformat(),
             fecha_limite_periodo(periodo, o["dia_limite"], plazo),
             o["valor_estimado"] or 0, "Programado", usuario, now()))
        log(con, cur.lastrowid, "estado", "", "Programado", usuario, "Periodo generado")
        creadas += 1
    con.commit()
    return creadas


def recalcular_limites(con, periodo, usuario):
    """Aplica el plazo actual a los gastos NO pagados del periodo (pisa fechas limite editadas a mano)."""
    plazo, n = plazo_pago(con), 0
    filas = con.execute("SELECT p.id, p.fecha_limite, o.dia_limite FROM gf_pago p"
                        " JOIN gf_obligacion o ON o.id=p.obligacion_id"
                        " WHERE p.periodo=? AND p.estado IN ('Programado','RC enviado')", (periodo,)).fetchall()
    for r in filas:
        nueva = fecha_limite_periodo(periodo, r["dia_limite"], plazo)
        if nueva != r["fecha_limite"]:
            con.execute("UPDATE gf_pago SET fecha_notificacion=?, fecha_limite=?, actualizado_por=?,"
                        " actualizado_en=? WHERE id=?",
                        (fecha_notificacion_periodo(periodo, r["dia_limite"]).isoformat(), nueva,
                         usuario, now(), r["id"]))
            log(con, r["id"], "fecha_limite", r["fecha_limite"], nueva, usuario,
                "Plazo de pago = %d dia(s)" % plazo)
            n += 1
    con.commit()
    return n


def periodos(con):
    return [r[0] for r in con.execute(
        "SELECT DISTINCT periodo FROM gf_pago ORDER BY periodo DESC").fetchall()]


# --------------------------------------------------------------------------
# Seguimiento
# --------------------------------------------------------------------------
SQL_SEG = """
SELECT p.id, p.periodo, o.centro_costo, o.base, o.categoria, o.servicio, o.operador, o.contrato,
       o.cajera, o.correo_cajera, o.correo_causacion, p.fecha_rc, p.fecha_notificacion, p.fecha_limite, p.valor_rc, p.estado, p.fecha_pago, p.valor_pagado,
       p.medio_pago, p.soporte_url, p.notas, p.actualizado_por, p.actualizado_en
FROM gf_pago p JOIN gf_obligacion o ON o.id = p.obligacion_id
"""


def enriquecer(df, fecha=None):
    """Agrega situacion, dias de retraso y a_tiempo (calculados contra la fecha limite)."""
    df = df.copy()
    if df.empty:
        for c in ("situacion", "dias_retraso", "a_tiempo"):
            df[c] = []
        return df
    h = pd.Timestamp(fecha or hoy())
    lim = pd.to_datetime(df["fecha_limite"], errors="coerce")
    pag = pd.to_datetime(df["fecha_pago"], errors="coerce")
    cerrado = df["estado"].isin(CERRADOS)
    retraso_pagado = (pag - lim).dt.days.clip(lower=0)
    retraso_abierto = (h - lim).dt.days.clip(lower=0)
    df["dias_retraso"] = retraso_pagado.where(cerrado, retraso_abierto).fillna(0).astype(int)
    df["a_tiempo"] = (pag <= lim).where(cerrado)

    def sit(r_estado, r_lim, r_pag):
        if r_estado in CERRADOS:
            return "Pagado a tiempo" if (pd.notna(r_pag) and pd.notna(r_lim) and r_pag <= r_lim) \
                else "Pagado tarde"
        if pd.isna(r_lim):
            return "Sin fecha limite"
        d = (r_lim - h).days
        if d < 0:
            return "Vencido"
        if d == 0:
            return "Vence hoy"
        if d <= 3:
            return "Por vencer (3 dias)"
        return "Al dia"
    df["situacion"] = [sit(e, l, p) for e, l, p in zip(df["estado"], lim, pag)]
    return df


def seguimiento(con, periodo=None, cajera=None, categoria=None, estado=None, fecha=None):
    sql, args, w = SQL_SEG, [], []
    if periodo:
        w.append("p.periodo=?"); args.append(periodo)
    if categoria:
        w.append("o.categoria=?"); args.append(categoria)
    if estado:
        w.append("p.estado=?"); args.append(estado)
    if w:
        sql += " WHERE " + " AND ".join(w)
    sql += " ORDER BY p.fecha_limite, o.categoria, o.centro_costo"
    df = _df(con, sql, args)
    if cajera:   # comparacion sin tildes ni espacios dobles (UPPER de SQLite no maneja tildes)
        clave = _sin_tildes(_espacios(cajera)).upper()
        df = df[df["cajera"].map(lambda x: _sin_tildes(_espacios(x)).upper()) == clave]
    return enriquecer(df, fecha)


def get_pago(con, pid):
    r = con.execute("SELECT * FROM gf_pago WHERE id=?", (pid,)).fetchone()
    return dict(r) if r else None


def registrar_pago(con, pid, fecha_pago, valor, medio, soporte_url, notas, usuario):
    """La cajera (o Tesoreria) marca el pago. Devuelve (ok, mensaje)."""
    p = get_pago(con, pid)
    if not p:
        return False, "Registro no encontrado."
    if p["estado"] in CERRADOS:
        return False, "Este gasto ya figura como pagado."
    if _f(valor) <= 0:
        return False, "El valor pagado debe ser mayor a cero."
    fp = pd.to_datetime(fecha_pago).date()
    if fp > hoy():
        return False, "La fecha de pago no puede ser futura."
    con.execute("UPDATE gf_pago SET estado='Pagado', fecha_pago=?, valor_pagado=?, medio_pago=?,"
                " soporte_url=?, notas=?, actualizado_por=?, actualizado_en=? WHERE id=?",
                (fp.isoformat(), _f(valor), medio, _s(soporte_url),
                 _s(notas) or p["notas"], usuario, now(), pid))
    log(con, pid, "estado", p["estado"], "Pagado", usuario,
        "Pago %s por %s" % (fp.isoformat(), _f(valor)))
    con.commit()
    return True, "Pago registrado."


def registrar_rc(con, pid, fecha_rc, valor_rc, usuario):
    p = get_pago(con, pid)
    if not p or p["estado"] in CERRADOS:
        return False, "No se puede modificar."
    con.execute("UPDATE gf_pago SET estado='RC enviado', fecha_rc=?, valor_rc=?,"
                " actualizado_por=?, actualizado_en=? WHERE id=?",
                (pd.to_datetime(fecha_rc).date().isoformat(), _f(valor_rc), usuario, now(), pid))
    log(con, pid, "estado", p["estado"], "RC enviado", usuario, "RC %s" % _f(valor_rc))
    con.commit()
    return True, "RC registrado."


def cambiar_estado(con, pid, nuevo, usuario, motivo=""):
    """Uso de Tesoreria: cualquier estado (correcciones, soporte cargado, reabrir)."""
    p = get_pago(con, pid)
    if not p or nuevo not in ESTADOS:
        return False, "Estado invalido."
    sets = "estado=?, actualizado_por=?, actualizado_en=?"
    args = [nuevo, usuario, now()]
    if nuevo in ABIERTOS:   # reabrir: limpia el pago para no falsear el cumplimiento
        sets += ", fecha_pago=NULL, valor_pagado=NULL"
    con.execute("UPDATE gf_pago SET " + sets + " WHERE id=?", args + [pid])
    log(con, pid, "estado", p["estado"], nuevo, usuario, motivo)
    con.commit()
    return True, "Estado actualizado."


def editar_pago(con, pid, fecha_limite, valor_rc, soporte_url, notas, usuario):
    p = get_pago(con, pid)
    if not p:
        return False, "Registro no encontrado."
    cambios = {"fecha_limite": _s(fecha_limite), "valor_rc": _f(valor_rc),
               "soporte_url": _s(soporte_url), "notas": _s(notas)}
    for k, v in cambios.items():
        if _s(p[k]) != _s(v):
            log(con, pid, k, p[k], v, usuario, "Edicion Tesoreria")
    con.execute("UPDATE gf_pago SET fecha_limite=?, valor_rc=?, soporte_url=?, notas=?,"
                " actualizado_por=?, actualizado_en=? WHERE id=?",
                (cambios["fecha_limite"], cambios["valor_rc"], cambios["soporte_url"],
                 cambios["notas"], usuario, now(), pid))
    con.commit()
    return True, "Guardado."


# --------------------------------------------------------------------------
# Indicadores
# --------------------------------------------------------------------------
def indicadores(df):
    cerr = df[df["estado"].isin(CERRADOS)]
    n_cerr = len(cerr)
    a_tiempo = int((cerr["a_tiempo"] == True).sum()) if n_cerr else 0  # noqa: E712
    return {
        "total": len(df),
        "pagados": n_cerr,
        "valor_pagado": float(cerr["valor_pagado"].fillna(0).sum()) if n_cerr else 0.0,
        "pendientes": int((~df["estado"].isin(CERRADOS)).sum()) if len(df) else 0,
        "valor_pendiente": float(df.loc[~df["estado"].isin(CERRADOS), "valor_rc"].fillna(0).sum())
        if len(df) else 0.0,
        "vencidos": int((df["situacion"] == "Vencido").sum()) if len(df) else 0,
        "vencen_hoy": int((df["situacion"] == "Vence hoy").sum()) if len(df) else 0,
        "pagados_a_tiempo": a_tiempo,
        "pct_a_tiempo": (a_tiempo / n_cerr * 100) if n_cerr else None,
        "dias_retraso_prom": float(cerr.loc[cerr["a_tiempo"] == False, "dias_retraso"].mean())  # noqa: E712
        if n_cerr and (cerr["a_tiempo"] == False).any() else 0.0,  # noqa: E712
    }


def cumplimiento_por(df, col):
    """% de pagos a tiempo, cantidad y valor pagado agrupado por 'col' (cajera, categoria, periodo)."""
    cerr = df[df["estado"].isin(CERRADOS)]
    if cerr.empty:
        return pd.DataFrame(columns=[col, "Pagos", "A tiempo", "% a tiempo", "Valor pagado"])
    g = cerr.groupby(col).agg(Pagos=("id", "count"),
                              **{"A tiempo": ("a_tiempo", lambda s: int((s == True).sum()))},  # noqa
                              **{"Valor pagado": ("valor_pagado", "sum")}).reset_index()
    g["% a tiempo"] = (g["A tiempo"] / g["Pagos"] * 100).round(1)
    return g


# --------------------------------------------------------------------------
# Respaldo (la base de Streamlit Cloud es efimera: exporta/restaura el historico)
# --------------------------------------------------------------------------
def exportar_xlsx(con):
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        _df(con, "SELECT * FROM gf_obligacion").to_excel(xw, sheet_name="Catalogo", index=False)
        _df(con, "SELECT * FROM gf_pago").to_excel(xw, sheet_name="Seguimiento", index=False)
        _df(con, "SELECT * FROM gf_historial").to_excel(xw, sheet_name="Historial", index=False)
    return buf.getvalue()


def restaurar_xlsx(con, raw):
    """Reemplaza las 3 tablas con el contenido de un respaldo. Devuelve (ok, mensaje)."""
    try:
        hojas = pd.read_excel(io.BytesIO(raw), sheet_name=["Catalogo", "Seguimiento", "Historial"],
                              dtype=str)
    except Exception:
        return False, "El archivo no es un respaldo valido (faltan hojas Catalogo/Seguimiento/Historial)."
    con.execute("DELETE FROM gf_recordatorio")
    for tabla, hoja in (("gf_historial", "Historial"), ("gf_pago", "Seguimiento"),
                        ("gf_obligacion", "Catalogo")):
        con.execute("DELETE FROM " + tabla)
        df = hojas[hoja]
        if df.empty:
            continue
        df = df.astype(object).where(df.notna(), None)
        cols = list(df.columns)
        con.executemany(
            "INSERT INTO %s (%s) VALUES (%s)" % (tabla, ",".join(cols), ",".join("?" * len(cols))),
            [tuple(None if v is None else (v.item() if hasattr(v, "item") else v) for v in row)
             for row in df.itertuples(index=False, name=None)])
    con.commit()
    if es_externa(con):
        con.resync_ids(["gf_obligacion", "gf_pago", "gf_historial"])
    return True, "Respaldo restaurado."


def reset_gf(con):
    for t in ("gf_recordatorio", "gf_historial", "gf_pago", "gf_obligacion"):
        con.execute("DELETE FROM " + t)
    con.commit()


# --------------------------------------------------------------------------
# Recordatorios enviados (evita repetir el mismo aviso)
# --------------------------------------------------------------------------
def recordatorios_enviados(con):
    return {(r[0], r[1]) for r in con.execute("SELECT pago_id, nivel FROM gf_recordatorio").fetchall()}


def registrar_recordatorio(con, pago_id, nivel, fecha, destinatarios):
    ya = con.execute("SELECT 1 FROM gf_recordatorio WHERE pago_id=? AND nivel=?", (pago_id, nivel)).fetchone()
    if not ya:
        con.execute("INSERT INTO gf_recordatorio (pago_id, nivel, fecha, destinatarios) VALUES (?,?,?,?)",
                    (pago_id, nivel, str(fecha), destinatarios))
        con.commit()


def historial_recordatorios(con, limite=200):
    return _df(con, "SELECT r.fecha, r.nivel, r.destinatarios, o.centro_costo, o.servicio, p.periodo"
                    " FROM gf_recordatorio r JOIN gf_pago p ON p.id=r.pago_id"
                    " JOIN gf_obligacion o ON o.id=p.obligacion_id ORDER BY r.id DESC LIMIT %d" % int(limite))
