import base64
from unittest.mock import patch
from uuid import uuid4

import requests
from lxml import etree as ET

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user
from odoo.tools import file_open

from ..models.dte import child, serialize
from ..services import g4s
from .test_g4s import envelope
from .xml_schemas import validate_unsigned


@tagged("post_install", "-at_install")
class TestInvoices(AccountTestInvoicingCommon):
    country_code = "GT"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with file_open("base/tests/minimal.pdf", "rb") as pdf:
            cls.pdf = pdf.read()
        cls.company = cls.env.company
        state = cls.env["res.country.state"].search([("country_id", "=", cls.env.ref("base.gt").id)], limit=1)
        if not state:
            state = cls.env["res.country.state"].create({
                "country_id": cls.env.ref("base.gt").id, "name": "Guatemala", "code": "GT",
            })
        cls.company.with_context(no_vat_validation=True).write({
            "vat": "1234567-8", "street": "Calle 1", "city": "Guatemala", "state_id": state.id, "zip": "01001",
            "g4s_test_requestor": str(uuid4()), "g4s_environment": "test",
        })
        cls.journal = cls.company_data["default_journal_sale"]
        cls.journal.g4s_dte_type = "FACT"
        cls.vat = cls.tax_sale_a.copy({"name": "IVA excluido G4S", "amount": 12, "price_include_override": "tax_excluded"})

    def setUp(self):
        super().setUp()
        self.documents = {}
        self.calls = []
        self.issue_pdf = self.pdf
        self.combined_pdf = self.pdf
        self.pdf_only_response = None
        self.expected_url = g4s.ENDPOINTS["test"]
        mock = patch.object(g4s.requests, "post", side_effect=self.fake_service)
        self.http = mock.start()
        self.addCleanup(mock.stop)

    def fake_service(self, url, data, **kwargs):
        self.assertEqual(url, self.expected_url)
        request = ET.fromstring(data).find(".//{*}RequestTransaction")
        transaction, cmd, value, extra = [request.findtext("{*}" + key) for key in ("Transaction", "Data1", "Data2", "Data3")]
        self.calls.append(cmd if transaction == "SYSTEM_REQUEST" else transaction)
        if transaction == "LOOKUP_ISSUED_INTERNAL_ID":
            self.assertEqual((value, extra), ("", "XML PDF"))
            guid = self.documents[cmd]
            return envelope(f'<Result UUID="{guid}"/>'.encode())
        if transaction == "GET_DOCUMENT":
            if extra == "PDF":
                self.assertEqual(value, "")
                self.assertIn(cmd, self.documents)
                return self.pdf_only_response or envelope(self.pdf, guid=cmd)
            self.assertEqual((value, extra), ("", "XML PDF"))
            return envelope(self.documents[cmd], self.combined_pdf, cmd)
        validate_unsigned(base64.b64decode(value))
        if cmd == "VOID_DOCUMENT":
            self.assertEqual(extra, "XML")
            return envelope(base64.b64decode(value))
        self.assertIn(cmd, ("POST_DOCUMENT_SAT_PDF", "POST_DOCUMENT_SAT"))
        self.assertNotIn(extra, self.documents)
        root = ET.fromstring(base64.b64decode(value))
        guid = str(uuid4()).upper()
        cert = child(root.find(".//{*}DTE"), "Certificacion")
        child(cert, "NumeroAutorizacion", guid, Serie=guid[:8], Numero="10001")
        child(cert, "FechaHoraCertificacion", "2026-01-10T12:00:00-06:00")
        self.documents[extra] = guid
        self.documents[guid] = serialize(root)
        return envelope(self.documents[guid], self.issue_pdf if cmd == "POST_DOCUMENT_SAT_PDF" else b"", guid)

    def invoice(self, taxes=None, price=100, **kwargs):
        taxes = self.vat if taxes is None else taxes
        return self.env["account.move"].create({
            "move_type": "out_invoice", "partner_id": self.partner_a.id,
            "journal_id": self.journal.id, "invoice_date": fields.Date.today(),
            "invoice_line_ids": [Command.create({
                "product_id": self.product_a.id, "name": "Café & té", "quantity": 2,
                "price_unit": price, "tax_ids": [Command.set(taxes.ids)],
            })],
            **kwargs,
        })

    def test_pdf_received_with_certificate(self):
        move = self.invoice()
        move.action_post()
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF"])
        self.assertEqual(base64.b64decode(move.g4s_pdf), self.pdf)
        self.assertEqual(base64.b64decode(move.g4s_xml), self.documents[move.g4s_uuid])
        self.assertEqual(move.g4s_pdf_name, f"{move.g4s_uuid}.pdf")

    def test_pdf_received_before_xml(self):
        def pdf_first(*args, **kwargs):
            result = self.fake_service(*args, **kwargs)
            if self.calls[-1] == "POST_DOCUMENT_SAT_PDF":
                guid = ET.fromstring(result.content).findtext(".//{*}DocumentGUID")
                return envelope(self.pdf, guid=guid)
            return result

        self.http.side_effect = pdf_first
        self.combined_pdf = b""
        move = self.invoice()
        move.action_post()
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF", "GET_DOCUMENT"])
        self.assertEqual(base64.b64decode(move.g4s_pdf), self.pdf)
        self.assertEqual(base64.b64decode(move.g4s_xml), self.documents[move.g4s_uuid])

    def test_legacy_invoice_pdf_only_query(self):
        self.company.g4s_request_pdf = False
        move = self.invoice()
        move.action_post()
        self.assertFalse(move.g4s_pdf)
        self.company.g4s_request_pdf = True
        self.combined_pdf = b""
        original = move.g4s_uuid, move.g4s_xml, move.g4s_internal_id
        move.action_g4s_download()
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT", "GET_DOCUMENT", "GET_DOCUMENT"])
        self.assertEqual(base64.b64decode(move.g4s_pdf), self.pdf)
        self.assertEqual(original, (move.g4s_uuid, move.g4s_xml, move.g4s_internal_id))

    def test_download_xml_and_pdf_in_response_data3(self):
        self.issue_pdf = b""
        move = self.invoice()
        move.action_post()
        original = move.g4s_uuid, move.g4s_xml, move.g4s_internal_id
        self.http.reset_mock()
        self.http.side_effect = None
        self.http.return_value = envelope(self.documents[move.g4s_uuid], guid=move.g4s_uuid, data3=self.pdf)
        move.action_g4s_download()
        self.http.assert_called_once()
        request = ET.fromstring(self.http.call_args.kwargs["data"])
        self.assertEqual(request.findtext(".//{*}Transaction"), "GET_DOCUMENT")
        self.assertEqual(request.findtext(".//{*}Data1"), move.g4s_uuid)
        self.assertEqual(request.findtext(".//{*}Data3"), "XML PDF")
        self.assertEqual(base64.b64decode(move.g4s_pdf), self.pdf)
        self.assertEqual(original, (move.g4s_uuid, move.g4s_xml, move.g4s_internal_id))

    def test_missing_pdf_preserves_certificate(self):
        self.issue_pdf = b"%PDF-1.5\ntruncated"
        self.combined_pdf = b""
        self.pdf_only_response = envelope(pdf=b"<html>Error</html>")
        move = self.invoice()
        move.action_post()
        with self.assertRaisesRegex(UserError, move.g4s_uuid):
            move.action_g4s_download()
        self.assertEqual(move.state, "posted")
        self.assertFalse(move.g4s_pdf)
        self.assertEqual(base64.b64decode(move.g4s_xml), self.documents[move.g4s_uuid])
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF", "GET_DOCUMENT", "GET_DOCUMENT"])

    def test_pdf_with_wrong_uuid(self):
        self.issue_pdf = self.combined_pdf = b""
        self.pdf_only_response = envelope(pdf=self.pdf, guid=str(uuid4()))
        move = self.invoice()
        move.action_post()
        with self.assertRaisesRegex(UserError, "UUID.*no coincide"):
            move.action_g4s_download()
        self.assertFalse(move.g4s_pdf)
        self.assertTrue(move.g4s_xml)

    def test_mismatched_xml_stops_pdf_query(self):
        self.issue_pdf = self.combined_pdf = b""
        move = self.invoice()
        move.action_post()
        original_xml = move.g4s_xml
        self.documents[move.g4s_uuid] = self.documents[move.g4s_uuid].replace(
            move.g4s_uuid.encode(), str(uuid4()).encode(),
        )
        with self.assertRaisesRegex(UserError, "UUID.*no coincide"):
            move.action_g4s_download()
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF", "GET_DOCUMENT"])
        self.assertFalse(move.g4s_pdf)
        self.assertEqual(move.g4s_xml, original_xml)

    def test_post_download_and_void(self):
        self.issue_pdf = b""
        move = self.invoice()
        move.action_post()
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.g4s_uuid, self.documents[move.g4s_internal_id])
        self.assertEqual(move.g4s_issuer, "12345678")
        self.assertFalse(move.g4s_pdf)
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(root.findtext(".//{*}GranTotal"), "224.000000")
        self.assertEqual(root.findtext(".//{*}MontoImpuesto"), "24.000000")
        self.assertEqual(root.findtext(".//{*}Descripcion"), "Café & té")
        move.action_g4s_download()
        self.assertTrue(base64.b64decode(move.g4s_pdf).startswith(b"%PDF"))
        with self.assertRaises(UserError):
            move.button_draft()
        with self.assertRaises(AccessError):
            move.g4s_uuid = "alterado"
        with self.assertRaises(UserError):
            move.action_g4s_void()
        move.g4s_void_reason = "Error de digitación"
        move.action_g4s_void()
        self.assertEqual(move.state, "cancel")
        self.assertTrue(move.g4s_voided_at)
        void = ET.fromstring(base64.b64decode(move.g4s_void_xml)).find(".//{*}DatosGenerales")
        self.assertEqual(void.get("FechaEmisionDocumentoAnular"), move.g4s_issued_at)
        self.assertEqual(void.get("NumeroDocumentoAAnular"), move.g4s_uuid)
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF", "GET_DOCUMENT", "VOID_DOCUMENT"])
        self.assertFalse(move.copy().g4s_uuid)

    def test_switch_environment_keeps_original_service(self):
        self.issue_pdf = b""
        self.assertEqual(self.company.g4s_test_url, g4s.ENDPOINTS["test"])
        self.assertEqual(self.company.g4s_prod_url, g4s.ENDPOINTS["prod"])
        self.expected_url = "https://pruebasfel.g4sdocumenta.com/v2/servicio.asmx"
        prod_url = "https://fel.g4sdocumenta.com/v2/servicio.asmx"
        self.company.write({
            "g4s_test_url": self.expected_url + "?wsdl",
            "g4s_prod_url": prod_url,
            "g4s_prod_requestor": str(uuid4()),
        })
        test_move = self.invoice()
        test_move.action_post()
        self.assertEqual(test_move.g4s_environment, "test")

        self.company.g4s_environment = "prod"
        test_move.action_g4s_download()
        test_move.g4s_void_reason = "Prueba de cambio de ambiente"
        test_move.action_g4s_void()
        self.expected_url = prod_url
        prod_move = self.invoice()
        prod_move.action_post()
        self.assertEqual(prod_move.g4s_environment, "prod")
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF", "GET_DOCUMENT", "VOID_DOCUMENT", "POST_DOCUMENT_SAT_PDF"])
        for call, environment in zip(self.http.call_args_list, ["test", "test", "test", "prod"]):
            request = ET.fromstring(call.kwargs["data"])
            self.assertEqual(request.findtext(".//{*}Requestor"), self.company[f"g4s_{environment}_requestor"])

    def test_reject_wrong_company_urls(self):
        custom = "https://servicio.g4sdocumenta.com/servicio.asmx"
        for values in (
            {"g4s_prod_url": g4s.ENDPOINTS["test"]},
            {"g4s_test_url": g4s.ENDPOINTS["prod"]},
            {"g4s_test_url": custom, "g4s_prod_url": custom + "?WSDL"},
        ):
            with self.subTest(values=values), self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.company.write(values)
        self.http.assert_not_called()

    def test_recover_after_timeout(self):
        self.expected_url = "https://pruebasfel.g4sdocumenta.com/v2/factwsfront.asmx"
        self.company.g4s_test_url = self.expected_url
        move = self.invoice()

        def lost_response(*args, **kwargs):
            self.fake_service(*args, **kwargs)
            raise requests.Timeout
        self.http.side_effect = lost_response
        with self.assertRaises(UserError), self.env.cr.savepoint():
            move.action_post()
        self.assertEqual(move.state, "draft")
        self.http.side_effect = self.fake_service
        move.action_g4s_recover()
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.g4s_uuid, self.documents[move._g4s_id()])
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF", "LOOKUP_ISSUED_INTERNAL_ID", "GET_DOCUMENT"])

    def test_rejected_void_keeps_invoice_posted(self):
        move = self.invoice()
        move.action_post()
        move.g4s_void_reason = "Prueba"
        self.http.side_effect = lambda *args, **kwargs: envelope(error="Rechazo")
        with self.assertRaisesRegex(UserError, "Rechazo"):
            move.action_g4s_void()
        self.assertEqual(move.state, "posted")
        self.assertFalse(move.g4s_voided_at)

    def test_journal_without_g4s(self):
        self.journal.g4s_dte_type = False
        move = self.invoice()
        move.action_post()
        move.button_draft()
        self.http.assert_not_called()

    def test_phrases_and_discount(self):
        phrases = self.env["g4sfel.phrase"].create([
            {"name": "General", "kind": 1, "scenario": 1}, {"name": "Adicional", "kind": 2, "scenario": 1},
        ])
        self.company.g4s_phrase_ids = phrases[0]
        move = self.invoice(taxes=self.tax_sale_a, price=112)
        move.g4s_phrase_ids = phrases
        move.invoice_line_ids.discount = 10
        move.action_post()
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(len(root.findall(".//{*}Frase")), 2)
        self.assertEqual(root.findtext(".//{*}Descuento"), "22.400000")
        self.assertEqual(root.findtext(".//{*}GranTotal"), "201.600000")
        with self.assertRaises(UserError):
            move.g4s_phrase_ids = False
        with self.assertRaises(UserError):
            phrases[0].kind = 4

    def test_quarterly_phrase_ignores_legacy_resolution(self):
        phrase = self.env["g4sfel.phrase"].create({
            "name": "Frase 1", "kind": 1, "scenario": 1,
            "resolution": "1", "resolution_date": "2026-12-29",
        })
        self.journal.g4s_phrase_ids = phrase
        move = self.invoice()
        move.action_post()
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(root.find(".//{*}Frase").attrib, {"TipoFrase": "1", "CodigoEscenario": "1"})
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF"])
        self.assertEqual(phrase.resolution, "1")

    def test_direct_payment_resolution(self):
        phrase = self.env["g4sfel.phrase"].create({
            "name": "Pago directo", "kind": 1, "scenario": 3,
            "resolution": "SAT-1234", "resolution_date": "2025-02-01",
        })
        self.company.g4s_phrase_ids = phrase
        move = self.invoice()
        move.action_post()
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(root.find(".//{*}Frase").attrib, {
            "TipoFrase": "1", "CodigoEscenario": "3",
            "NumeroResolucion": "SAT-1234", "FechaResolucion": "2025-02-01",
        })

    def test_electronic_regime_resolution_without_date(self):
        for scenario, number in ((1, "1234"), (2, "X" * 50)):
            phrase = self.env["g4sfel.phrase"].create({
                "name": "Régimen electrónico", "kind": 7, "scenario": scenario, "resolution": number,
            })
            move = self.invoice(g4s_phrase_ids=[Command.set(phrase.ids)])
            move.action_post()
            root = ET.fromstring(base64.b64decode(move.g4s_xml))
            self.assertEqual(root.find(".//{*}Frase").attrib, {
                "TipoFrase": "7", "CodigoEscenario": str(scenario), "NumeroResolucion": number,
            })

    def test_invalid_resolution(self):
        for number in (False, "1", "123", "A   B", "X" * 51):
            with self.subTest(number=number), self.assertRaisesRegex(ValidationError, "4 a 50"), self.env.cr.savepoint():
                self.env["g4sfel.phrase"].create({
                    "name": "Pago directo", "kind": 1, "scenario": 3,
                    "resolution": number, "resolution_date": "2025-02-01",
                })
        with self.assertRaisesRegex(ValidationError, "fecha de resolución"), self.env.cr.savepoint():
            self.env["g4sfel.phrase"].create({
                "name": "Pago directo", "kind": 1, "scenario": 3, "resolution": "1234",
            })
        self.http.assert_not_called()

    def test_credit_note(self):
        move = self.invoice()
        move.action_post()
        credit = move._reverse_moves()
        credit.action_post()
        self.assertEqual(credit.g4s_type, "NCRE")
        note = ET.fromstring(base64.b64decode(credit.g4s_xml)).find(".//{*}ReferenciasNota")
        self.assertEqual(note.get("NumeroAutorizacionDocumentoOrigen"), move.g4s_uuid)

    def test_export_and_terms(self):
        self.journal.write({"g4s_dte_type": "FCAM", "g4s_export": True})
        self.partner_a.write({"country_id": self.env.ref("base.us").id, "street": "1st Avenue"})
        move = self.invoice(
            taxes=self.env["account.tax"], g4s_special_id="EXT123", g4s_country_name="Estados Unidos",
            invoice_payment_term_id=self.pay_terms_b.id,
        )
        move.action_post()
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(root.findtext(".//{*}PaisConsignatario"), "Estados Unidos")
        self.assertEqual(root.findtext(".//{*}CodigoUnidadGravable"), "2")
        self.assertEqual(len(root.findall(".//{*}Abono")), 2)
        self.assertEqual(root.find(".//{*}Receptor").get("TipoEspecial"), "EXT")

    def test_untaxed_documents(self):
        for kind in ("FPEQ", "FCAP", "RECI", "RDON", "NABN"):
            with self.subTest(kind=kind):
                self.journal.g4s_dte_type = kind
                move = self.invoice(taxes=self.env["account.tax"], move_type="out_refund" if kind == "NABN" else "out_invoice")
                move.action_post()
                root = ET.fromstring(base64.b64decode(move.g4s_xml))
                self.assertIsNone(root.find(".//{*}Impuestos"))
                self.assertEqual(move.g4s_type, kind)

    def test_special_invoice(self):
        journal = self.company_data["default_journal_purchase"]
        journal.g4s_dte_type = "FESP"
        taxes = self.tax_purchase_a | self.env["account.tax"].search([
            ("company_id", "=", self.company.id), ("type_tax_use", "=", "purchase"),
            ("amount", "in", [-5, -12]),
        ])
        move = self.invoice(taxes=taxes, price=112, move_type="in_invoice", journal_id=journal.id,
                            g4s_id_type="CUI", g4s_special_id="1234567890123")
        move.action_post()
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(root.findtext(".//{*}GranTotal"), "224.000000")
        self.assertEqual(root.findtext(".//{*}RetencionIVA"), "24.000000")
        self.assertEqual(root.findtext(".//{*}RetencionISR"), "10.000000")
        self.assertEqual(root.findtext(".//{*}TotalMenosRetenciones"), "190.000000")

    def test_debit_note(self):
        origin = self.invoice()
        origin.action_post()
        move = self.invoice(debit_origin_id=origin.id)
        move.action_post()
        self.assertEqual(move.g4s_type, "NDEB")
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(root.find(".//{*}ReferenciasNota").get("NumeroAutorizacionDocumentoOrigen"), origin.g4s_uuid)

    def test_recovery_rejects_changed_line(self):
        move = self.invoice()
        with self.assertRaises(RuntimeError), self.env.cr.savepoint():
            move.action_post()
            raise RuntimeError("rollback")
        move.invoice_line_ids.name = "Otro producto"
        with self.assertRaisesRegex(UserError, "Items"):
            move.action_g4s_recover()
        self.assertEqual(move.state, "draft")
        self.assertFalse(move.g4s_uuid)

    def test_unsupported_tax_stops_before_sending_batch(self):
        other = self.vat.copy({"name": "Otro impuesto", "amount": 15})
        moves = self.invoice() | self.invoice(taxes=other)
        with self.assertRaisesRegex(UserError, "no está admitido"):
            moves.action_post()
        self.http.assert_not_called()
        self.assertEqual(set(moves.mapped("state")), {"draft"})

    def test_invoice_user(self):
        user = new_test_user(self.env, login="g4s_invoice", groups="account.group_account_invoice",
                             company_id=self.company.id)
        move = self.invoice().with_user(user)
        with self.assertRaises(AccessError):
            move.company_id.read(["g4s_test_requestor"])
        with self.assertRaises(AccessError):
            move.company_id.write({"g4s_test_url": "https://pruebasfel.g4sdocumenta.com/v2/servicio.asmx"})
        move.action_post()
        self.assertEqual(move.state, "posted")
        with self.assertRaises(AccessError):
            move.action_g4s_void()
        self.assertEqual(self.calls, ["POST_DOCUMENT_SAT_PDF"])

    def test_no_issue_on_future_soft_post(self):
        future = fields.Date.add(fields.Date.today(), months=1)
        move = self.invoice(invoice_date=future, date=future)
        move._post(soft=True)
        self.assertEqual(move.state, "draft")
        self.http.assert_not_called()

    def test_round_globally(self):
        self.company.tax_calculation_rounding_method = "round_globally"
        move = self.invoice(taxes=self.tax_sale_a, price=2.13)
        move.invoice_line_ids.quantity = 1
        move.invoice_line_ids.copy({"move_id": move.id})
        move.action_post()
        root = ET.fromstring(base64.b64decode(move.g4s_xml))
        self.assertEqual(root.findtext(".//{*}GranTotal"), "4.260000")
        self.assertEqual(len(root.findall(".//{*}Item")), 2)

    def test_neutralized_database(self):
        self.env["ir.config_parameter"].sudo().set_param("database.is_neutralized", "true")
        self.company.write({"g4s_environment": "prod", "g4s_prod_requestor": str(uuid4())})
        move = self.invoice()
        with self.assertRaisesRegex(UserError, "neutralizada"):
            move.action_post()
        self.assertEqual(move.state, "draft")
        self.http.assert_not_called()

    def test_report(self):
        move = self.invoice()
        move.action_post()
        html, _format = self.env["ir.actions.report"]._render_qweb_html("account.account_invoices", move.ids)
        self.assertIn(move.g4s_uuid.encode(), html)
        self.assertIn(b"PRUEBAS", html)
        self.assertEqual(move.g4s_pdf_name, f"{move.g4s_uuid}.pdf")

    def test_no_manual_certificate_or_post(self):
        move = self.invoice()
        with self.assertRaises(UserError):
            move.write({"state": "posted"})
        with self.assertRaises(AccessError):
            move.with_context(default_g4s_uuid=str(uuid4())).copy()
        self.http.assert_not_called()

    def test_wrong_response_does_not_attach(self):
        move = self.invoice()
        def different_invoice(*args, **kwargs):
            self.fake_service(*args, **kwargs)
            guid = self.documents[move._g4s_id()]
            return envelope(self.documents[guid].replace(b"224.000000", b"225.000000"), guid=guid)
        self.http.side_effect = different_invoice
        with self.assertRaisesRegex(UserError, "no coincide"):
            move.action_post()
        self.assertEqual(move.state, "draft")
        self.assertFalse(move.g4s_uuid)

    def test_phrase_company(self):
        other = self.env["res.company"].sudo().create({"name": "Otra compañía FEL"})
        phrase = self.env["g4sfel.phrase"].sudo().create({
            "company_id": other.id, "name": "Solo otra compañía", "kind": 1, "scenario": 1,
        })
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.company.sudo().g4s_phrase_ids = phrase
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.invoice().sudo().g4s_phrase_ids = phrase
        self.http.assert_not_called()
