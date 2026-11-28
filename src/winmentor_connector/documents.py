"""Render only the proven incoming document subset; never accept raw DocImp lines."""

from datetime import date

from .errors import ConnectorError
from .models import ARTICLE_KINDS, CATALOG_WRITES, WRITES, Request


def render_incoming(request: Request, operator: str, partner: str | None = None):
    """partner: the supplier's code as WinMENTOR stores it, when the connector resolved it."""
    if request.operation not in WRITES:
        raise ConnectorError("CAPABILITY_UNAVAILABLE")
    p = request.payload

    def formatted(value):
        return date.fromisoformat(value).strftime("%d.%m.%Y")

    if request.operation == "incoming.invoice.import":
        return render_invoice(request, operator, partner, formatted)
    lines = [
        "[InfoPachet]",
        f"AnLucru={request.year}",
        f"LunaLucru={request.month}",
        "TipDocument=FACTURA INTRARE",
        f"TipDocImpus={3 if request.operation == 'incoming.delivery.import' else 1}",
        "TotalFacturi=1",
        f"Logon={operator}",
        "[Factura_1]",
        "Operatie=A",
        f"NrDoc={p['number']}",
        f"Data={formatted(p['date'])}",
        f"NrNir={p['receipt_number']}",
        f"DataNir={formatted(p['receipt_date'])}",
        f"CodFurnizor={partner or p['partner']}",
        "Operat=D",
        # A later revision of a deleted upstream document: the delivery note stays marked annulled.
        *(["Anulat=D"] if p.get("annul") else []),
        f"TotalArticole={len(p['lines'])}",
        f"Observatii={p['notes']}",
        "[Items_1]",
    ]
    for i, line in enumerate(p["lines"], 1):
        values = [
            line["article"],
            line["unit"],
            line["quantity"],
            line["price"],
            line["warehouse"],
            "",
            "",
            "",
            "",
            "",
            "",
        ]
        lines.append(f"Item_{i}=" + ";".join(values))
        if line["accounting_type"]:
            lines.append(f"Item_{i}_TipContabil={line['accounting_type']}")
    return lines


def render_invoice(request: Request, operator: str, partner: str | None, formatted):
    """A supplier invoice (0.1.13): selector 9 when its lines are on delivery notes, else 1. Operated from
    since v0.1.15 (assuming pre-import review in the upstream app); earlier versions imported unoperated
    like WinMENTOR's SPV import. The series is passed via SerieDoc."""
    p = request.payload
    on_notes = any("notice" in line for line in p["lines"])
    lines = [
        "[InfoPachet]",
        f"AnLucru={request.year}",
        f"LunaLucru={request.month}",
        "TipDocument=FACTURA INTRARE",
        f"TipDocImpus={9 if on_notes else 1}",
        "TotalFacturi=1",
        f"Logon={operator}",
        "[Factura_1]",
        "Operatie=A",
        f"NrDoc={p['number'] or ''}",
        f"ClasificareSAFT={p.get('kind', 380)}",
        f"Data={formatted(p['date'])}",
        *([f"SerieDoc={p['series']}"] if p["series"] else []),
        f"NrNir={p['receipt_number']}",
        f"DataNir={formatted(p['receipt_date'])}",
        f"CodFurnizor={partner or p['partner']}",
        *([f"Scadenta={formatted(p['due_date'])}"] if p.get("due_date") else []),
        "Operat=D",
        *(["TaxareInversa=D"] if p.get("reverse_charge") else []),
        f"TotalArticole={len(p['lines'])}",
        f"Observatii={p['notes']}",
        "[Items_1]",
    ]
    for i, line in enumerate(p["lines"], 1):
        values = [line["article"], line["unit"], line["quantity"], line["price"], line["warehouse"],
                  "", "", "", "", "", line.get("notes", "")]
        lines.append(f"Item_{i}=" + ";".join(values))
        if "vat" in line:
            lines.append(f"Item_{i}_TVA={line['vat']}")
        if "notice" in line:
            lines.append(f"Item_{i}_NrAviz={line['notice']}")
        if line["accounting_type"]:
            lines.append(f"Item_{i}_TipContabil={line['accounting_type']}")
    return lines


def render_article(request: Request):
    """AddProduct's fields, numbered from 0 (verified in lab tests): 0 CodExtern, 1 name, 3 kind
    (1 service, 0 good), 4 unit, 5 serial type, 6 VAT percent, 12 a good's accounting type symbol, 16 a service's
    account. The rest stay empty."""
    if request.operation not in CATALOG_WRITES:
        raise ConnectorError("CAPABILITY_UNAVAILABLE")
    p = request.payload
    values = [""] * 21
    values[0], values[1], values[3], values[4], values[5], values[6] = (
        p["code"], p["name"], ARTICLE_KINDS[p["kind"]], p["unit"], "0", str(p["vat"]))
    values[12] = p.get("accounting_type", "")
    values[16] = p.get("account", "")
    return ";".join(values)
