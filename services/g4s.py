"""G4S Documenta, SOAP 1.1. No se registra el sobre porque contiene el Requestor."""
import base64
import binascii
import re
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import requests
from lxml import etree as ET


SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
WS = "http://www.fact.com.mx/schema/ws"
ENDPOINTS = {
    "test": "https://pruebasfel.g4sdocumenta.com/webservicefront/factwsfront.asmx",
    "prod": "https://fel.g4sdocumenta.com/webservicefront/factwsfront.asmx",
}


class G4SError(Exception):
    """Error que se puede mostrar al operador."""


def service_url(environment, value):
    """Validar el destino antes de enviar el Requestor y los datos del DTE."""
    match = re.fullmatch(
        r"https://(?P<host>(?:[a-z0-9-]+\.)+g4sdocumenta\.com)(?::443)?"
        r"(?P<path>(?:/[\w.-]+)+\.asmx)(?:\?wsdl)?",
        (value or "").strip(), flags=re.IGNORECASE | re.ASCII,
    )
    if not match:
        raise G4SError(
            "Ingrese la URL HTTPS del servicio G4S en un subdominio de g4sdocumenta.com "
            "con terminación .asmx o .asmx?WSDL."
        )
    host = match["host"].lower()
    for name, endpoint in ENDPOINTS.items():
        if name != environment and host == urlsplit(endpoint).hostname:
            raise G4SError("La URL del servicio G4S corresponde al otro ambiente.")
    # ?WSDL describe el contrato. Las transacciones SOAP se envían al servicio .asmx.
    return f"https://{host}{match['path']}"


def parse_xml(content):
    try:
        parser = ET.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
        root = ET.fromstring(content, parser)
        if root.getroottree().docinfo.doctype:
            raise G4SError("G4S devolvió un XML con DTD.")
        return root
    except ET.XMLSyntaxError as exc:
        raise G4SError("G4S devolvió un XML vacío o inválido.") from exc


def _decode(value):
    try:
        return base64.b64decode("".join(value.split()), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise G4SError("G4S devolvió datos en base64 inválidos.") from exc


def _optional_data(result, field):
    # Un adjunto dañado no debe impedir guardar el XML certificado.
    try:
        return _decode(result.findtext("{*}ResponseData/{*}" + field, ""))
    except G4SError:
        return b""


def _is_pdf(data):
    return data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:]


def valid_uuid(value):
    try:
        result = UUID(value.strip())
        if result.int:
            return str(result).upper()
    except (ValueError, AttributeError):
        pass
    raise G4SError("G4S no devolvió un número de autorización válido.")


@dataclass(frozen=True)
class Response:
    xml: bytes
    pdf: bytes
    guid: str


def parse_response(content, requestor):
    envelope = parse_xml(content)
    body = envelope.find(f"{{{SOAP}}}Body")
    if body is None:
        raise G4SError("Respuesta SOAP de G4S sin cuerpo.")

    def safe(value):
        return re.sub(re.escape(requestor), "***", " ".join(value.split()), flags=re.I)[:600]

    fault = body.find(f"{{{SOAP}}}Fault")
    if fault is not None:
        raise G4SError("Error SOAP de G4S. " + safe(fault.findtext("{*}faultstring", "")))
    result = body.find("{*}RequestTransactionResponse/{*}RequestTransactionResult")
    if result is None:
        raise G4SError("G4S no devolvió RequestTransactionResult.")
    response = result.find("{*}Response")
    if response is None:
        raise G4SError("La respuesta de G4S no incluye el resultado.")
    if response.findtext("{*}Result", "").strip().lower() not in ("true", "1"):
        details = " ".join(response.findtext("{*}" + key, "") for key in ("Code", "Description", "Hint"))
        raise G4SError("G4S rechazó la solicitud. " + safe(details))
    guid = response.findtext("{*}Identifier/{*}DocumentGUID", "").strip()
    first = _decode(result.findtext("{*}ResponseData/{*}ResponseData1", ""))
    second = _optional_data(result, "ResponseData2")
    # Una consulta de solo PDF puede entregarlo como primer resultado.
    xml, pdf = (second, first) if first.startswith(b"%PDF-") else (first, second)
    # GET_DOCUMENT con «XML PDF» también entrega el XML en el primer campo y el PDF en el tercero.
    if not _is_pdf(pdf):
        pdf = _optional_data(result, "ResponseData3")
    return Response(xml, pdf if _is_pdf(pdf) else b"", guid)


def lookup_uuid(response):
    if response.xml:
        root = parse_xml(response.xml)
        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            names = {"uuid", "documentguid", "numeroautorizacion"}
            if ET.QName(node).localname.lower() in names and node.text:
                return valid_uuid(node.text)
            for key, value in node.items():
                if ET.QName(key).localname.lower() in names:
                    return valid_uuid(value)
    return valid_uuid(response.guid)


class Client:
    def __init__(self, environment, nit, requestor, username, *, url=None, request_pdf=True):
        self.url = service_url(environment, ENDPOINTS[environment] if url is None else url)
        self.issue_command = "POST_DOCUMENT_SAT_PDF" if request_pdf else "POST_DOCUMENT_SAT"
        self.nit = nit
        self.requestor = requestor
        self.username = username

    def _request(self, transaction, data1, data2, data3):
        envelope = ET.Element(f"{{{SOAP}}}Envelope", nsmap={"soap": SOAP, "ws": WS})
        ET.SubElement(envelope, f"{{{SOAP}}}Header")
        body = ET.SubElement(envelope, f"{{{SOAP}}}Body")
        request = ET.SubElement(body, f"{{{WS}}}RequestTransaction")
        for name, value in (
            ("Requestor", self.requestor), ("Transaction", transaction),
            ("Country", "GT"), ("Entity", self.nit), ("User", self.requestor),
            ("UserName", self.username), ("Data1", data1), ("Data2", data2), ("Data3", data3),
        ):
            ET.SubElement(request, f"{{{WS}}}{name}").text = value
        try:
            http = requests.post(
                self.url,
                data=ET.tostring(envelope, encoding="utf-8", xml_declaration=True),
                headers={
                    "Content-Type": "text/xml; charset=utf-8",
                    "SOAPAction": f'"{WS}/RequestTransaction"',
                },
                timeout=(10, 60),
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise G4SError("No se pudo confirmar la respuesta de G4S. Verifique el estado del DTE.") from exc
        if http.status_code != 200:
            if http.status_code == 500 and b"Fault" in http.content:
                parse_response(http.content, self.requestor)
            raise G4SError(f"Error HTTP {http.status_code} al consultar G4S.")
        return parse_response(http.content, self.requestor)

    def issue(self, xml, internal_id):
        return self._request("SYSTEM_REQUEST", self.issue_command, base64.b64encode(xml), internal_id)

    def void(self, xml):
        return self._request("SYSTEM_REQUEST", "VOID_DOCUMENT", base64.b64encode(xml), "XML")

    def get(self, guid, *, pdf_only=False):
        guid = valid_uuid(guid)
        result = self._request("GET_DOCUMENT", guid, "", "PDF" if pdf_only else "XML PDF")
        if result.guid and valid_uuid(result.guid) != guid:
            raise G4SError("El UUID devuelto por G4S no coincide con el documento solicitado.")
        return result

    def lookup(self, internal_id):
        response = self._request("LOOKUP_ISSUED_INTERNAL_ID", internal_id, "", "XML PDF")
        return lookup_uuid(response)
