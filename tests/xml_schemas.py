"""Validación opcional con el directorio XSD de Catalogo-FEL de la SAT."""
import os
from functools import lru_cache
from pathlib import Path

from lxml import etree as ET

from ..models.dte import DTE, EXPORT, NOTE, SPECIAL, TERMS, VOID


FILES = {
    DTE: "GT_Documento-0.2.1.xsd",
    VOID: "GT_AnulacionDocumento-0.1.0.xsd",
    NOTE: "GT_Complemento_Referencia_Nota-0.1.0.xsd",
    SPECIAL: "GT_Complemento_Fac_Especial-0.1.0.xsd",
    EXPORT: "GT_Complemento_Exportaciones-0.1.0.xsd",
    TERMS: "GT_Complemento_Cambiaria-0.1.0.xsd",
}


@lru_cache
def schema(folder, namespace):
    tree = ET.parse(str(folder / FILES[namespace]))
    for element in tree.findall("{*}import"):
        element.set("schemaLocation", str(folder / "xmldsig-core-schema.xsd"))
    if namespace == DTE:
        for uri in (NOTE, SPECIAL, EXPORT, TERMS):
            tree.getroot().insert(0, ET.Element(
                "{http://www.w3.org/2001/XMLSchema}import", namespace=uri, schemaLocation=str(folder / FILES[uri]),
            ))
    # POST_DOCUMENT_SAT_PDF, POST_DOCUMENT_SAT y VOID_DOCUMENT se entregan sin la firma que incorpora G4S.
    for element in tree.findall(".//{*}element[@ref='ds:Signature']"):
        element.getparent().remove(element)
    # En XSD 1.0 libxml2 interpreta ^ y $ como caracteres literales. El catálogo
    # los usa como anclas para NIT y dirección. El patrón XSD ya abarca todo el valor.
    for pattern in tree.findall(".//{*}pattern"):
        value = pattern.get("value")
        if value.endswith("$"):
            pattern.set("value", value[:-1].removeprefix("^").replace("|^(", "|("))
    return ET.XMLSchema(tree)


def validate_unsigned(xml):
    directory = os.getenv("G4SFEL_XSD_DIR")
    if directory:
        root = ET.fromstring(xml)
        schema(Path(directory), ET.QName(root).namespace).assertValid(root)
