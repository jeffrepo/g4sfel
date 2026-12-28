"""Comprueba que el documento devuelto por G4S corresponde a la operación."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from lxml import etree as ET

from .g4s import G4SError, parse_xml, valid_uuid


@dataclass(frozen=True)
class Certificate:
    guid: str
    series: str
    number: str
    issued: str
    certified: str
    issuer: str
    receiver: str


def _required(node, path):
    target = node.find(path)
    if target is None:
        raise G4SError("El XML de G4S está incompleto. Falta " + path.split("}")[-1] + ".")
    return target


def _identity(emission):
    header = _required(emission, "{*}DatosGenerales")
    issuer = _required(emission, "{*}Emisor")
    receiver = _required(emission, "{*}Receptor")
    try:
        total = Decimal(emission.findtext("{*}Totales/{*}GranTotal", ""))
    except InvalidOperation as exc:
        raise G4SError("Total inválido en el XML de G4S.") from exc
    return (
        header.get("Tipo"), header.get("CodigoMoneda"), header.get("FechaHoraEmision", "")[:10],
        issuer.get("NITEmisor"), issuer.get("CodigoEstablecimiento"), receiver.get("IDReceptor"),
        receiver.get("TipoEspecial"), header.get("Exp"), total,
    )


def _detail(node):
    # Al recuperar se admite otra hora de envío, pero no líneas o complementos diferentes.
    text = (node.text or "").strip()
    name = ET.QName(node).localname
    if name in {"Cantidad", "PrecioUnitario", "Precio", "Descuento", "Total",
                "MontoGravable", "MontoImpuesto", "GranTotal", "MontoAbono"}:
        try:
            text = Decimal(text)
        except InvalidOperation as exc:
            raise G4SError("Valor numérico inválido en el DTE recuperado.") from exc
    return name, dict(node.items()), text, [_detail(n) for n in node if isinstance(n.tag, str)]


def read_certificate(response, expected_xml, expected_guid=None, recovering=False):
    doc = _required(parse_xml(response.xml), "{*}SAT/{*}DTE")
    emission = _required(doc, "{*}DatosEmision")
    expected = _required(parse_xml(expected_xml), "{*}SAT/{*}DTE/{*}DatosEmision")
    if _identity(expected) != _identity(emission):
        raise G4SError("El DTE recibido no coincide con el emisor, receptor, fecha, moneda, tipo o total de la factura.")
    if recovering:
        for name in ("Emisor", "Receptor", "Frases", "Items", "Complementos"):
            original, received = expected.find("{*}" + name), emission.find("{*}" + name)
            if (original is None) != (received is None) or (original is not None and _detail(original) != _detail(received)):
                raise G4SError(f"El nodo {name} del DTE recuperado no coincide con la factura.")
    cert = _required(doc, "{*}Certificacion")
    auth = _required(cert, "{*}NumeroAutorizacion")
    guid = valid_uuid(auth.text)
    if expected_guid and guid != valid_uuid(expected_guid):
        raise G4SError("El UUID certificado no coincide con el documento solicitado.")
    series, number = auth.get("Serie"), auth.get("Numero")
    stamp = cert.findtext("{*}FechaHoraCertificacion")
    if not series or not number or not stamp:
        raise G4SError("Certificación de G4S sin serie, número o fecha.")
    return Certificate(
        guid, series, number, emission.find("{*}DatosGenerales").get("FechaHoraEmision"),
        stamp, emission.find("{*}Emisor").get("NITEmisor"), emission.find("{*}Receptor").get("IDReceptor"),
    )


def check_void(xml, guid):
    data = _required(parse_xml(xml), "{*}SAT/{*}AnulacionDTE/{*}DatosGenerales")
    if valid_uuid(data.get("NumeroDocumentoAAnular")) != guid:
        raise G4SError("La constancia de anulación corresponde a otro DTE.")
