import base64
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import requests
from lxml import etree as ET

from odoo.tests import TransactionCase

from ..services import g4s


def envelope(xml=b"", pdf=b"", guid="", error="", *, data3=None):
    root = ET.Element(f"{{{g4s.SOAP}}}Envelope", nsmap={"soap": g4s.SOAP})
    body = ET.SubElement(root, f"{{{g4s.SOAP}}}Body")
    wrapper = ET.SubElement(body, "RequestTransactionResponse", xmlns=g4s.WS)
    result = ET.SubElement(wrapper, "RequestTransactionResult")
    response = ET.SubElement(result, "Response")
    if guid:
        ET.SubElement(ET.SubElement(response, "Identifier"), "DocumentGUID").text = guid
    ET.SubElement(response, "Result").text = "false" if error else "true"
    ET.SubElement(response, "Description").text = error
    data = ET.SubElement(result, "ResponseData")
    ET.SubElement(data, "ResponseData1").text = base64.b64encode(xml)
    ET.SubElement(data, "ResponseData2").text = base64.b64encode(pdf)
    if data3 is not None:
        ET.SubElement(data, "ResponseData3").text = base64.b64encode(data3)
    return SimpleNamespace(content=ET.tostring(root), status_code=200)


class TestSoap(TransactionCase):
    def setUp(self):
        super().setUp()
        self.key = str(uuid4())
        self.client = g4s.Client("test", "1234567", self.key, "A&B")

    def test_soap(self):
        doc = b"<Documento/>"
        with patch.object(g4s.requests, "post", return_value=envelope(doc)) as post:
            self.assertEqual(self.client.issue(doc, "ID-1").xml, doc)
        args, kwargs = post.call_args
        self.assertEqual(args[0], g4s.ENDPOINTS["test"])
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["headers"]["SOAPAction"], f'"{g4s.WS}/RequestTransaction"')
        root = ET.fromstring(kwargs["data"])
        request = root.find(f"{{{g4s.SOAP}}}Body/{{{g4s.WS}}}RequestTransaction")
        self.assertEqual([n.text for n in request], [
            self.key, "SYSTEM_REQUEST", "GT", "1234567", self.key, "A&B",
            "POST_DOCUMENT_SAT_PDF", base64.b64encode(doc).decode(), "ID-1",
        ])

    def test_errors_and_redaction(self):
        with patch.object(g4s.requests, "post", return_value=envelope(error=f"NIT inválido {self.key}")) as post:
            with self.assertRaisesRegex(g4s.G4SError, "NIT inválido") as raised:
                self.client.issue(b"<DTE/>", "ID-1")
            post.assert_called_once()
            self.assertNotIn(self.key, str(raised.exception))
        with patch.object(g4s.requests, "post", side_effect=requests.Timeout) as post:
            with self.assertRaises(g4s.G4SError):
                self.client.issue(b"<DTE/>", "ID-1")
            post.assert_called_once()

    def test_service_url(self):
        url = "https://PruebasFEL.g4sdocumenta.com:443/nuevaRuta/FactWS.asmx?WSDL"
        client = g4s.Client("test", "1234567", self.key, "A&B", url=url)
        with patch.object(g4s.requests, "post", return_value=envelope()) as post:
            client.get(str(uuid4()))
        self.assertEqual(post.call_args.args[0], "https://pruebasfel.g4sdocumenta.com/nuevaRuta/FactWS.asmx")
        self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_invalid_service_urls(self):
        for url in (
            "", "http://pruebasfel.g4sdocumenta.com/service.asmx",
            "https://pruebasfel.g4sdocumenta.com/invoice/login.aspx",
            "https://pruebasfel.g4sdocumenta.com.example.org/service.asmx",
            "https://user@pruebasfel.g4sdocumenta.com/service.asmx",
            "https://pruebasfel.g4sdocumenta.com/service.asmx?token=value",
            "https://pruebasfel.g4sdocumenta.com/service.asmx#fragment",
            g4s.ENDPOINTS["prod"],
        ):
            with self.subTest(url=url), self.assertRaises(g4s.G4SError):
                g4s.Client("test", "1234567", self.key, "A&B", url=url)

    def test_invalid_pdf_base64_keeps_xml(self):
        doc = b"<Documento/>"
        content = envelope(doc, pdf=b"x", data3=b"x").content.replace(b"eA==", b"*")
        response = g4s.parse_response(content, self.key)
        self.assertEqual(response.xml, doc)
        self.assertFalse(response.pdf)

    def test_pdf_in_third_field(self):
        doc = b"<Documento/>"
        pdf = b"%PDF-1.5\n%%EOF\n"
        for second in (b"", b"<Otro/>", b"%PDF-1.5\ntruncated", b"x"):
            with self.subTest(second=second):
                content = envelope(doc, pdf=second, data3=pdf).content.replace(b"eA==", b"*")
                response = g4s.parse_response(content, self.key)
                self.assertEqual(response.xml, doc)
                self.assertEqual(response.pdf, pdf)

    def test_invalid_responses(self):
        for content in (b"<html/>", b"<!DOCTYPE x><x/>", b"not XML", envelope(b"x").content.replace(b"eA==", b"*")):
            with self.assertRaises(g4s.G4SError):
                g4s.parse_response(content, self.key)
