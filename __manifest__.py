{
    "name": "G4S FEL Guatemala",
    "summary": "Certificación, consulta y anulación de DTE con G4S Documenta",
    "version": "19.0.1.2.0",
    "category": "Accounting/Accounting",
    "license": "LGPL-3",
    "author": "jeffrepo",
    "depends": ["account", "account_debit_note"],
    "data": [
        "security/ir.model.access.csv",
        "security/phrase_rules.xml",
        "views/configuration.xml",
        "views/account_move.xml",
        "views/report_invoice.xml",
    ],
    "installable": True,
}
