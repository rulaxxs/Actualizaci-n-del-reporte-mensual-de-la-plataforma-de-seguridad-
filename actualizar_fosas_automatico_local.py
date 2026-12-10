r"""Descubre el PDF oficial nuevo y usa las etapas del ETL sin Airflow.

Desde ETL-SIEEJ:
    .\.venv\Scripts\python.exe ..\reporte_nuevo_para_enviar\actualizar_fosas_automatico_local.py --corte 2026-10
    .\.venv\Scripts\python.exe ..\reporte_nuevo_para_enviar\actualizar_fosas_automatico_local.py --corte 2026-10 --cargar

Sin --cargar solo descubre, descarga, transforma y valida; no escribe en PostgreSQL.
"""

import argparse
from contextlib import closing
from getpass import getpass
import os
from pathlib import Path
import re
import sys

import psycopg2


CARPETA = Path(__file__).resolve().parent
sys.path.insert(0, str(CARPETA.parent / "ETL-SIEEJ"))

from actualizar_fosas_local import (  # noqa: E402
    BASE_ESPERADA,
    HOSTS_LOCALES,
    interpretar_corte,
    preparar_clave_para_cargador,
    validar_base,
    verificar_carga,
    verificar_nombre_corte,
)


def validar_base_y_catalogo_directo(settings, clave, corte, corregir_corte=False):
    """Consulta ambas bases locales sin usar la tabla foránea de postgres_fdw."""
    if (settings.DB_NAME != BASE_ESPERADA or settings.DB_HOST not in HOSTS_LOCALES
            or str(settings.DB_PORT) != "5432"):
        raise ValueError("La configuración no apunta a la base local de pruebas; no se cargó nada.")
    conexion = dict(host=settings.DB_HOST, port=settings.DB_PORT,
                    user=settings.DB_USER, password=clave, connect_timeout=5)
    with closing(psycopg2.connect(dbname=BASE_ESPERADA, **conexion)) as base:
        with base.cursor() as cursor:
            cursor.execute("SELECT current_database(), MAX(fecha_corte) FROM cat_publicaciones")
            nombre, anterior = cursor.fetchone()
            if nombre != BASE_ESPERADA:
                raise ValueError("La conexión llegó a una base inesperada; no se cargó nada.")
            if anterior is not None and (corte < anterior or
                                         (corte == anterior and not corregir_corte)):
                raise ValueError(
                    f"El corte {corte:%Y-%m} no es posterior al último cargado "
                    f"({anterior:%Y-%m}); no se reemplazará ningún corte."
                )
            if corregir_corte and corte != anterior:
                raise ValueError("Solo se puede corregir el último corte ya cargado.")
    from core.utils.normalize import normalize_text

    with closing(psycopg2.connect(dbname="cvegeo_pruebas", **conexion)) as catalogo:
        with catalogo.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "cvegeo_pruebas":
                raise ValueError("La conexión al catálogo llegó a una base inesperada.")
            cursor.execute(
                "SELECT nomgeo, cve_mun FROM cvegeo_municipalities WHERE cve_ent = 14"
            )
            municipios = cursor.fetchall()
    if len(municipios) != 125 or any(nombre is None or clave_mun is None
                                     for nombre, clave_mun in municipios):
        raise ValueError("El catálogo local no contiene los 125 municipios de Jalisco.")
    mapeo = {normalize_text(nombre): clave_mun for nombre, clave_mun in municipios}
    if len(mapeo) != 125:
        raise ValueError("El catálogo contiene nombres municipales duplicados.")
    return anterior, mapeo


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corte", type=interpretar_corte, required=True, help="Corte esperado AAAA-MM")
    parser.add_argument("--cargar", action="store_true", help="Cargar el corte validado en la base local de pruebas")
    parser.add_argument("--sin-fdw", action="store_true",
                        help="Leer municipios desde cvegeo_pruebas sin cargar postgres_fdw.dll")
    parser.add_argument("--corregir-corte", action="store_true",
                        help="Reemplazar únicamente el último corte ya cargado, después de validarlo")
    args = parser.parse_args()
    if args.corregir_corte and (not args.cargar or not args.sin_fdw):
        parser.error("--corregir-corte requiere --cargar y --sin-fdw.")

    os.environ.setdefault("DB_HOST", "127.0.0.1")
    os.environ.setdefault("DB_PORT", "5432")
    os.environ.setdefault("DB_NAME", BASE_ESPERADA)
    from core.pipelines.fosas_clandestinas.stages.extract import FosasClandestinasExtract
    import core.pipelines.fosas_clandestinas.stages.transform as modulo_transformacion

    clave = None
    if args.cargar:
        clave = os.getenv("DB_PASSWORD") or getpass("Contraseña de PostgreSQL (no se mostrará): ")
        if not clave:
            raise ValueError("No se proporcionó contraseña; no se cargó nada.")
        os.environ["DB_PASSWORD"] = clave
        from core.pipelines.fosas_clandestinas.config import settings

        catalogo_directo = None
        if args.sin_fdw:
            anterior, catalogo_directo = validar_base_y_catalogo_directo(
                settings, clave, args.corte, args.corregir_corte
            )
        else:
            anterior = validar_base(settings, clave, args.corte)
        print(f"Base verificada: {settings.DB_NAME}; último corte: {anterior or 'ninguno'}.")

    # source() descubre el registro en el servidor; action() descarga el PDF.
    extractor = FosasClandestinasExtract()
    publicaciones = [p for p in extractor.source() if p["fecha_corte"] == args.corte]
    if len(publicaciones) != 1:
        raise ValueError(
            f"Se esperaban una publicación para {args.corte:%Y-%m}; se encontraron {len(publicaciones)}. "
            "No se cargó nada. Revisa la página oficial y el listado del servidor."
        )
    publicacion = publicaciones[0]
    verificar_nombre_corte(publicacion["archivo"], args.corte)
    print(f"Fuente: {publicacion['url']}")
    descargadas = extractor.action(publicaciones)

    import pandas as pd

    # La edición de noviembre imprime 11//2026 en el sitio 262.
    modulo_transformacion.MONTH_YEAR_RE = re.compile(r"^(\d{1,2})/{1,2}(\d{2,4})$")
    transformados = modulo_transformacion.FosasClandestinasTransform().action(pd.DataFrame(descargadas))
    filas = transformados["stg"]
    if filas.empty or filas["fecha_inicio"].isna().any():
        raise ValueError("El ETL no pudo extraer filas válidas con fecha de inicio; no se cargó nada.")
    if filas["fecha_inicio"].gt(args.corte).any():
        raise ValueError("Hay fechas de inicio posteriores al corte; no se cargó nada.")
    numerados = filas.loc[filas["consecutivo"] > 0, "consecutivo"].nunique()
    numeros = {int(n) for n in filas.loc[filas["consecutivo"] > 0, "consecutivo"]}
    faltantes = sorted(set(range(1, max(numeros, default=0) + 1)) - numeros)
    if not numeros or faltantes:
        raise ValueError(f"Faltan sitios numerados en el PDF extraído: {faltantes[:20]}; no se cargó nada.")
    especial = filas["consecutivo"].eq(0).any()
    print(
        f"Validación: corte {args.corte:%Y-%m}; {len(filas)} renglones; "
        f"{numerados} sitios numerados"
        + (" y un registro especial sin número (oct-18)." if especial else ".")
    )
    print("Compara estas cifras con el PDF oficial antes de cargar.")
    if not args.cargar:
        print("Solo validación: PostgreSQL no se modificó. Repite con --cargar después de revisar.")
        return

    import core.pipelines.fosas_clandestinas.stages.load as modulo_carga

    preparar_clave_para_cargador(settings, clave)
    if args.sin_fdw:
        def obtener_municipios_sin_fdw(session, table="cvegeo_municipalities",
                                      key="nomgeo", value="cve_mun", cve_ent=None,
                                      is_normalize=False):
            if (table, key, value, cve_ent, is_normalize) != (
                    "cvegeo_municipalities", "nomgeo", "cve_mun", 14, True):
                raise ValueError("Se solicitó un catálogo distinto al validado.")
            return catalogo_directo

        modulo_carga.get_cvegeo_mapping = obtener_municipios_sin_fdw
    carga = modulo_carga.FosasClandestinasLoad(mode="update")
    try:
        cargadas = carga.action(transformados)
    finally:
        carga.db.disconnect()
    if cargadas != len(filas):
        raise RuntimeError("El ETL reportó un número distinto de renglones cargados.")
    meses = verificar_carga(settings, clave, args.corte, len(filas))
    print(f"Carga terminada: {cargadas} renglones; {meses} meses en la vista.")
    print("La base local está actualizada. El HTML y el sitio público no se modificaron.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, psycopg2.Error) as error:
        raise SystemExit(f"Error: {error}") from None
