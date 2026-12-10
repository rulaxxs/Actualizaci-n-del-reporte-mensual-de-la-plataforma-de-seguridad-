"""Añade una hoja a un XLSX sin reescribir sus hojas ni sus fórmulas."""

from html import escape
from datetime import date
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

HOJA = "Sitios de inhumación"
HOJAS_ANTERIORES = {"Inhumación mensual", "Inhumación detalle"}
ENCABEZADOS = (
    "Mes de inicio de procesamiento",
    "Número de sitios registrados",
    "Total preliminar de víctimas localizadas",
)
PATRON_MES = re.compile(r"^(?:ene|feb|mar|abr|may|jun|jul|ago|sep|oct|nov|dic)-\d{2}$")


def leer_datos(ruta: Path) -> list[tuple[str, int, int]]:
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    corte = date.fromisoformat(datos["corte"])
    if corte.day != 1:
        raise ValueError("El corte debe ser el primer día del mes.")
    mensual = datos["mensual"]
    if not isinstance(mensual, list) or not mensual:
        raise ValueError("Faltan las filas mensuales de inhumación.")
    filas = []
    for fila in mensual:
        if not isinstance(fila, list) or len(fila) != 3:
            raise ValueError("Cada fila de inhumación debe tener tres columnas.")
        mes, sitios, victimas = fila
        if not isinstance(mes, str) or not PATRON_MES.fullmatch(mes):
            raise ValueError(f"Mes de inhumación no válido: {mes!r}.")
        if any(isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in (sitios, victimas)):
            raise ValueError(f"Las cifras de {mes} deben ser enteros no negativos.")
        filas.append((mes, sitios, victimas))
    if len({fila[0] for fila in filas}) != len(filas):
        raise ValueError("Hay meses repetidos en la tabla de inhumación.")
    return filas


def antes(xml: bytes, cierre: bytes, contenido: bytes) -> bytes:
    if xml.count(cierre) != 1:
        raise ValueError(f"Estructura XLSX inesperada: {cierre!r}.")
    return xml.replace(cierre, contenido + cierre, 1)


def agregar_estilo(xml: bytes, grupo: str, contenido: bytes) -> tuple[bytes, int]:
    etiqueta = re.search(rb"<" + grupo.encode() + rb"\b[^>]*>", xml)
    cierre = ("</" + grupo + ">").encode()
    if etiqueta is None or xml.count(cierre) != 1:
        raise ValueError(f"No se encontró el grupo de estilos {grupo}.")
    cantidad = re.search(rb'\bcount="(\d+)"', etiqueta.group())
    if cantidad is None:
        raise ValueError(f"No se encontró el contador de estilos {grupo}.")
    indice = int(cantidad.group(1))
    nuevo = etiqueta.group().replace(cantidad.group(), f'count="{indice + 1}"'.encode(), 1)
    xml = xml[:etiqueta.start()] + nuevo + xml[etiqueta.end():]
    return antes(xml, cierre, contenido), indice


def estilos_nuevos(xml: bytes) -> tuple[bytes, dict[str, int]]:
    xml, fuente = agregar_estilo(xml, "fonts", b'<font><sz val="10"/><color rgb="FF111111"/><name val="Arial"/></font>')
    xml, negrita = agregar_estilo(xml, "fonts", b'<font><b/><sz val="14"/><color rgb="FF111111"/><name val="Arial"/></font>')
    xml, blanca = agregar_estilo(xml, "fonts", b'<font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Arial"/></font>')
    xml, oscuro = agregar_estilo(xml, "fills", b'<fill><patternFill patternType="solid"><fgColor rgb="FF303040"/><bgColor indexed="64"/></patternFill></fill>')
    xml, alterno = agregar_estilo(xml, "fills", b'<fill><patternFill patternType="solid"><fgColor rgb="FFF3F3F5"/><bgColor indexed="64"/></patternFill></fill>')
    ids = {}
    for nombre, font, fill, num, alineacion in (
        ("titulo", negrita, 0, 0, '<alignment vertical="center"/>'),
        ("encabezado", blanca, oscuro, 0, '<alignment horizontal="center" vertical="center" wrapText="1"/>'),
        ("normal", fuente, 0, 0, ""),
        ("alterno", fuente, alterno, 0, ""),
        ("numero", fuente, 0, 3, ""),
        ("numero_alterno", fuente, alterno, 3, ""),
    ):
        xf = (f'<xf numFmtId="{num}" fontId="{font}" fillId="{fill}" borderId="0" '
              f'xfId="0" applyFont="1" applyFill="1" applyNumberFormat="1" '
              f'applyAlignment="1">{alineacion}</xf>').encode()
        xml, ids[nombre] = agregar_estilo(xml, "cellXfs", xf)
    ET.fromstring(xml)
    return xml, ids


def texto(ref: str, valor: str, estilo: int) -> str:
    return f'<c r="{ref}" s="{estilo}" t="inlineStr"><is><t>{escape(valor)}</t></is></c>'


def nueva_hoja(filas: list[tuple[str, int, int]], estilos: dict[str, int]) -> bytes:
    renglones = [
        f'<row r="1" ht="30" customHeight="1">{texto("A1", HOJA, estilos["titulo"])}</row>',
        '<row r="2" ht="30" customHeight="1"/>',
        '<row r="4" ht="54" customHeight="1">'
        + "".join(texto(f"{col}4", titulo, estilos["encabezado"])
                  for col, titulo in zip("ABC", ENCABEZADOS)) + '</row>',
    ]
    for numero, (mes, sitios, victimas) in enumerate(filas, start=5):
        impar = numero % 2 == 1
        estilo_texto = estilos["alterno" if impar else "normal"]
        estilo_numero = estilos["numero_alterno" if impar else "numero"]
        renglones.append(
            f'<row r="{numero}">{texto(f"A{numero}", mes, estilo_texto)}'
            f'<c r="B{numero}" s="{estilo_numero}"><v>{sitios}</v></c>'
            f'<c r="C{numero}" s="{estilo_numero}"><v>{victimas}</v></c></row>'
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:C{len(filas) + 4}"/>'
        '<sheetViews><sheetView showGridLines="0" workbookViewId="0">'
        '<pane ySplit="4" topLeftCell="A5" activePane="bottomLeft" state="frozen"/>'
        '<selection pane="bottomLeft" activeCell="A5" sqref="A5"/>'
        '</sheetView></sheetViews><sheetFormatPr defaultRowHeight="15"/>'
        '<cols><col min="1" max="1" width="24" customWidth="1"/>'
        '<col min="2" max="2" width="30" customWidth="1"/>'
        '<col min="3" max="3" width="34" customWidth="1"/></cols>'
        f'<sheetData>{"".join(renglones)}</sheetData>'
        '<mergeCells count="1"><mergeCell ref="A1:C2"/></mergeCells>'
        '</worksheet>'
    )
    ET.fromstring(xml)
    return xml.encode("utf-8")


def combinar_sin_recalcular(entrada: Path, datos: Path, salida: Path) -> None:
    if not entrada.is_file() or entrada.suffix.lower() != ".xlsx":
        raise ValueError(f"No existe el Excel de incidencia: {entrada}")
    if salida.exists():
        raise FileExistsError(f"Ya existe el Excel: {salida}")
    filas = leer_datos(datos)
    with ZipFile(entrada) as original:
        nombres = set(original.namelist())
        esenciales = {"xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/styles.xml", "[Content_Types].xml"}
        if not esenciales <= nombres or original.testzip() is not None:
            raise ValueError("El Excel original está incompleto o dañado.")
        libro = original.read("xl/workbook.xml")
        raiz = ET.fromstring(libro)
        hojas = raiz.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheets")
        if hojas is None or not len(hojas):
            raise ValueError("El Excel no tiene hojas.")
        repetidas = ({HOJA} | HOJAS_ANTERIORES) & {h.get("name") for h in hojas}
        if repetidas:
            raise ValueError(f"El Excel ya contiene hojas de inhumación: {sorted(repetidas)}")
        id_hoja = max(int(h.get("sheetId")) for h in hojas) + 1
        relaciones = original.read("xl/_rels/workbook.xml.rels")
        ids_rel = [int(x) for x in re.findall(rb'\bId="rId(\d+)"', relaciones)]
        if not ids_rel:
            raise ValueError("Faltan relaciones en el Excel.")
        id_rel = max(ids_rel) + 1
        ids_arch = [int(m.group(1)) for nombre in nombres
                    if (m := re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", nombre))]
        id_arch = max(ids_arch, default=0) + 1
        ruta = f"xl/worksheets/sheet{id_arch}.xml"
        libro = antes(libro, b"</sheets>",
                      f'<sheet name="{escape(HOJA)}" sheetId="{id_hoja}" r:id="rId{id_rel}"/>'.encode())
        relaciones = antes(
            relaciones, b"</Relationships>",
            (f'<Relationship Id="rId{id_rel}" '
             f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
             f'Target="worksheets/sheet{id_arch}.xml"/>').encode(),
        )
        tipos = antes(
            original.read("[Content_Types].xml"), b"</Types>",
            (f'<Override PartName="/{ruta}" '
             f'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>').encode(),
        )
        estilos_xml, estilos = estilos_nuevos(original.read("xl/styles.xml"))
        cambios = {"xl/workbook.xml": libro, "xl/_rels/workbook.xml.rels": relaciones,
                   "[Content_Types].xml": tipos, "xl/styles.xml": estilos_xml}
        for xml in cambios.values():
            ET.fromstring(xml)
        salida.parent.mkdir(parents=True, exist_ok=True)
        temporal = salida.with_suffix(".xlsx.tmp")
        if temporal.exists():
            raise FileExistsError(f"Existe un temporal previo: {temporal}")
        try:
            with ZipFile(temporal, "w") as combinado:
                for elemento in original.infolist():
                    combinado.writestr(elemento, cambios.get(elemento.filename, original.read(elemento)))
                combinado.writestr(ruta, nueva_hoja(filas, estilos))
            with ZipFile(temporal) as comprobado:
                if comprobado.testzip() is not None:
                    raise ValueError("El Excel combinado está dañado.")
            temporal.replace(salida)
        finally:
            temporal.unlink(missing_ok=True)
    print(f"Excel combinado: {salida}")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--excel-incidencia", type=Path, required=True)
    parser.add_argument("--datos-inhumacion", type=Path, required=True)
    parser.add_argument("--salida", type=Path, required=True)
    args = parser.parse_args()
    combinar_sin_recalcular(args.excel_incidencia, args.datos_inhumacion, args.salida)


if __name__ == "__main__":
    main()
