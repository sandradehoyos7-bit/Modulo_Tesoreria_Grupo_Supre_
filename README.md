# Módulo de Tesorería Integral — Grupo Supre (Streamlit)

App **Streamlit** para cargar, validar y gestionar las cuentas por pagar (CxP) a partir del
reporte diario en Excel/CSV. Pensada para desplegarse gratis en **Streamlit Community Cloud**.

## Funcionalidades

- **Carga masiva** `.xlsx`/`.csv` con validación de estructura y **log de errores**.
- **Deduplicación (upsert)** por llave única `empresa | NIT | factura`: no duplica, incorpora
  nuevas y actualiza solo lo permitido.
- **Saldo Contable** (del archivo) vs **Saldo de Tesorería** (valor − abonos) + conciliación.
- **Gestión de facturas**: estados con máquina de transiciones, edición y trazabilidad.
- **Pagos/abonos** con validación de sobre-pago y recálculo automático de estado/saldo.
- **Dashboard** con KPIs y gráficos (antigüedad, estados, flujo de pagos, saldo por empresa).

---

## Opción A — Desplegar en Streamlit Cloud (recomendado, sin instalar nada)

### 1. Sube el proyecto a GitHub
- Crea una cuenta en https://github.com si no la tienes.
- Crea un repositorio nuevo, por ejemplo `tesoreria-supre` (puede ser privado).
- Sube **todos** estos archivos manteniendo la estructura:

```
tesoreria-supre/
├── streamlit_app.py
├── core.py
├── requirements.txt
├── cuentas_por_pagar_ejemplo.csv
├── .gitignore
└── .streamlit/
    └── config.toml
```

> La forma más simple sin usar la terminal: en tu repo de GitHub haz clic en
> **Add file → Upload files**, arrastra los archivos y la carpeta `.streamlit`, y confirma
> con **Commit changes**.

### 2. Conecta Streamlit Cloud
- Entra a https://share.streamlit.io e inicia sesión con tu cuenta de GitHub.
- Clic en **Create app → Deploy a public app from GitHub**.
- Selecciona tu repositorio, la rama `main` y, en **Main file path**, escribe:
  `streamlit_app.py`
- Clic en **Deploy**. En 1–2 minutos tendrás una URL pública tipo
  `https://tesoreria-supre.streamlit.app` para abrir desde cualquier navegador.

### 3. Prueba el flujo
1. **📤 Carga masiva** → sube `cuentas_por_pagar_ejemplo.csv` → revisa el resumen.
2. **📊 Dashboard** → KPIs y gráficos.
3. **📄 Facturas** → abre una, registra un abono parcial, observa el cambio de estado/saldo.
4. Sube el mismo archivo otra vez → verás `0 nuevas / 28 sin cambios` (no duplica).

---

## Opción B — Ejecutar en tu computador

Requisitos: Python 3.10+

```bash
cd tesoreria_streamlit
pip install -r requirements.txt
streamlit run streamlit_app.py
```

Se abre solo en `http://localhost:8501`.

---

## ⚠️ Importante sobre la persistencia de datos

Streamlit Community Cloud usa un **disco efímero**: la base `tesoreria.db` se guarda mientras
el contenedor está activo, pero **se reinicia** cuando la app "duerme" por inactividad o cuando
actualizas el código. Es perfecto para **demostrar y probar**, no para datos definitivos.

Para producción con datos persistentes y multiusuario, conecta una base externa (no requiere
cambiar la UI, solo `core.py`):

- **Supabase / Neon / Postgres** (gratis para empezar) — recomendado.
- **Google Sheets** vía `st.connection` para algo muy ligero.
- **Streamlit secrets** (`.streamlit/secrets.toml`) para guardar las credenciales de forma segura.

> Siguiente paso sugerido: añadir login con roles y segmentación por empresa, y migrar el
> almacenamiento a Postgres. La lógica de negocio (RN-01 a RN-11) ya está aislada en `core.py`,
> así que el cambio se concentra en las funciones de conexión y consulta.

## Estructura del código

- **`core.py`** — toda la lógica (sin Streamlit): base de datos, validación, upsert,
  pagos, estados, datos del dashboard. Fácil de testear y de migrar a otra base.
- **`streamlit_app.py`** — interfaz de usuario (navegación, formularios, tablas, gráficos).

---

## Categoría: Archivos Planos (dispersión de nómina)

Segunda categoría de la app (selector en la barra lateral). Genera archivos bancarios
para dispersión de nómina por **Empresa + Banco** (Bancolombia y Davivienda).

Submódulos:
- **Dispersión de Nómina:** cargas 2 archivos (Nómina e Información Bancaria), eliges la
  fecha de aplicación y ejecutas. El sistema une por **cédula**, valida, clasifica el banco
  (Bancolombia/Nequi → Bancolombia; Davivienda/Daviplata → Davivienda) y genera un `.xlsx`
  por cada empresa+banco, más el reporte de inconsistencias.
- **Historial:** ejecuciones anteriores con re-descarga de archivos.
- **Dashboard Planos:** empleados, valor dispersado, archivos y errores; resumen por empresa+banco.
- **Empresas / Cuentas Pagadoras / Consecutivos / Parámetros Bancarios:** maestros y configuración.

Archivos de ejemplo incluidos: `nomina_ejemplo.csv`, `info_bancaria_ejemplo.csv`.

Estructura del archivo de **Nómina**: `cedula, nombre, valor_pagar, empresa`.
Estructura del archivo de **Información Bancaria**: `cedula, nombre, tipo_cuenta, numero_cuenta, entidad_bancaria`.

> Las cuentas pagadoras (NIT pagador, cuenta a debitar, etc.) se configuran en **Cuentas Pagadoras**
> por Empresa + Banco; el encabezado Bancolombia las usa al generar el archivo.

---

## Categoría: Gastos fijos (seguimiento de pagos)

Tercera categoría de la app. Una fila por **obligación y periodo (AAAA-MM)**; es la base histórica.

**Cajera** (ve solo sus gastos): *Mis pagos* (marca el pago: fecha, valor, medio, enlace al soporte) y *Mi historial*.
**Tesorería**: *Tablero* (pagado, % a tiempo, vencidos, cumplimiento por cajera/categoría, evolución mensual),
*Seguimiento* (registrar pago/RC, corregir, trazabilidad), *Historial* (descarga a Excel),
*Catálogo* (carga la lista de SharePoint en Excel/CSV) y *Periodos y respaldo*.

Estados: Programado → RC enviado → Pagado → Soporte cargado. "Vencido" y "Pagado tarde" se calculan contra la fecha límite.

Flujo mensual: 1) Catálogo → importar; 2) Periodos y respaldo → *Generar periodo*; 3) las cajeras marcan los pagos.

### Usuarios (login)
Crea `.streamlit/secrets.toml` (en Streamlit Cloud: *Settings → Secrets*). Ver `secrets.toml.example`.
Sin este bloque la categoría corre en **modo demo** (sin login). El campo `nombre` de la cajera debe coincidir
con "Cajera responsable" del catálogo.

### Base de datos permanente (Supabase, gratis)
1. Crea un proyecto en https://supabase.com → **Project Settings → Database → Connection string → URI**
   (usa la del *Session pooler*; reemplaza `[YOUR-PASSWORD]` por tu clave; si tiene símbolos como `@` o `#`, codifícalos: `@`=`%40`, `#`=`%23`).
2. En Streamlit Cloud → **Settings → Secrets** agrega `gf_database_url = "postgresql://..."` (ver `secrets.toml.example`).
3. Reinicia la app. Las tablas `gf_*` se crean solas. En *Periodos y respaldo* verás "Almacenamiento: base externa".

Si defines la URL y no se puede conectar, la app muestra el error y **no** cae a SQLite (para no perder datos sin darte cuenta).
Para migrar lo que ya tengas en modo temporal: *Descargar respaldo* antes de configurar la URL y *Restaurar* después.
Solo Gastos fijos usa la base externa; CxP y Archivos planos siguen como estaban.

### Recordatorios automáticos por correo
Un script (`recordatorios.py`) corre **todos los días a las 7:00 a. m. (Colombia)** con GitHub Actions
(`.github/workflows/recordatorios.yml`), lee la misma base de Postgres y envía **un correo por cajera**:

| Cuándo | Aviso | Quién recibe |
|---|---|---|
| 3 días antes / 1 día antes / día límite | Vence en 3 días / mañana / HOY | Cajera |
| 1 día tarde | VENCIDO | Cajera + copia Tesorería |
| 3 días tarde | VENCIDO – escalamiento | Cajera + copia Tesorería y jefe |
| Después | Se repite cada 2 días hasta que se pague | igual |

Además Tesorería recibe un **resumen diario** (vencidos, por vencer, sin RC, y gastos sin correo de cajera).
No envía domingos, sábados ni festivos de Colombia; el día siguiente "se pone al día" sin duplicar avisos.
Un gasto pagado deja de recibir recordatorios. Solo se avisa lo que ya tiene RC enviado.

**Configuración (una vez)**
1. En el **catálogo** agrega la columna `CORREO CAJERA` (o llénala en la pantalla *Catálogo*).
2. En GitHub: **Settings → Secrets and variables → Actions → New repository secret**, crea:
   `GF_DATABASE_URL` (la misma de Supabase), `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`,
   `SMTP_TLS` (`starttls`, `ssl` o `none`), `TESORERIA_EMAIL`, `JEFE_EMAIL` (opcional) y `APP_URL` (link de la app).
   Microsoft 365: `smtp.office365.com`, puerto `587`, `starttls` (TI debe tener habilitado *SMTP autenticado* en ese buzón).
3. Prueba: **Actions → Recordatorios gastos fijos → Run workflow** (con *dry_run* marcado solo muestra lo que enviaría).
4. Para la pantalla *Recordatorios* de la app (vista previa y envío manual) agrega en Secrets de Streamlit la sección
   `[gf_recordatorios]` con las mismas claves (ver `secrets.toml.example`).

> GitHub pausa los flujos programados si el repositorio pasa 60 días sin actividad; vuelve a activarlo en la pestaña *Actions*.
