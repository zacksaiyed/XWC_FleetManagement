"""Map saved cargo charges to an unsubmitted native Sales Invoice."""
import json
from html import escape

import frappe
from frappe import _
from frappe.utils import cint, flt, nowdate
from vsd_fleet_ms.utils.dimension import set_dimension


def billing_item(row):
    if not row.get("service_item") or flt(row.get("rate")) <= 0:
        frappe.throw(_("Select a service Item and positive freight rate on the Cargo row."))
    item = frappe.get_doc("Item", row.service_item)
    if item.disabled or not item.is_sales_item or item.is_stock_item:
        frappe.throw(_("Cargo freight requires an enabled non-stock Sales Item."))
    qty, uom = 1, row.get("bill_uom") or item.stock_uom
    if cint(row.get("allow_bill_on_weight")):
        # Legacy optional custom fields are not installed on every site.
        uom = row.get("bill_uom")
        weight = flt(row.get("net_weight"))  # Cargo Detail stores kilograms.
        if uom in ("Kg", "kg", "Kilogram"):
            qty = weight
        elif uom in ("Tonne", "Tonnes"):
            qty = weight / 1000
        else:
            frappe.throw(_("Weight billing requires an explicit Kg or Tonne billing UOM."))
    if not uom or qty <= 0:
        frappe.throw(_("Cargo billing requires a valid UOM and positive quantity."))
    parts = []
    for label, field in (("VEHICLE", "assigned_truck" if row.get("transporter_type") == "In House" else "truck_number"),
                         ("ROUTE", "cargo_route"), ("TRIP", "created_trip")):
        if row.get(field):
            parts.append(label + ": " + escape(str(row.get(field))))
    return {"item_code": row.service_item, "qty": qty, "uom": uom,
            "rate": flt(row.rate), "description": "<br>".join(parts), "cargo_id": row.name}


def create_invoice(doc, rows):
    if frappe.session.user == "Guest":
        frappe.throw(_("Login required."), frappe.PermissionError)
    identity = json.loads(doc) if isinstance(doc, str) else doc
    selections = json.loads(rows) if isinstance(rows, str) else rows
    if not isinstance(identity, dict) or not identity.get("name"):
        frappe.throw(_("Save the Cargo Registration before invoicing."))
    if not isinstance(selections, list) or not selections:
        frappe.throw(_("Select at least one Cargo row."))
    names = [row.get("name") for row in selections if isinstance(row, dict)]
    if len(names) != len(selections) or not all(names) or len(names) != len(set(names)):
        frappe.throw(_("Select distinct saved Cargo rows."))
    # Serialize creation and retries for the same registration. Browser input
    # supplies identities only, never customer, company, currency or prices.
    source = frappe.get_doc("Cargo Registration", identity["name"], for_update=True)
    source.check_permission("write")
    if source.docstatus == 2:
        frappe.throw(_("Cancelled Cargo Registrations cannot be invoiced."))
    saved = {row.name: row for row in source.cargo_details}
    if any(name not in saved for name in names):
        frappe.throw(_("Selected Cargo row does not belong to this registration."))
    selected = [saved[name] for name in names]
    currencies = {row.get("currency") for row in selected}
    if len(currencies) != 1 or not next(iter(currencies)):
        frappe.throw(_("Select Cargo rows with one shared billing currency."))
    currency = next(iter(currencies))
    if frappe.db.get_value("Company", source.company, "is_group"):
        frappe.throw(_("Select an operating Company for Cargo billing."))
    linked = {row.invoice for row in selected if row.get("invoice")}
    if linked:
        if len(linked) != 1 or any(not row.get("invoice") for row in selected):
            frappe.throw(_("Some Cargo rows are already invoiced; open their linked invoices."))
        existing = frappe.get_doc("Sales Invoice", next(iter(linked)))
        existing.check_permission("read")
        if (existing.docstatus == 2 or existing.company != source.company
                or existing.customer != source.customer or existing.currency != currency
                or not set(names).issubset({row.get("cargo_id") for row in existing.items})):
            frappe.throw(_("Review the linked Sales Invoice before billing this Cargo again."))
        return existing
    invoice = frappe.new_doc("Sales Invoice")
    invoice.company, invoice.customer, invoice.currency = source.company, source.customer, currency
    invoice.posting_date = nowdate()
    invoice.custom_invoice_no = source.name
    for row in selected:
        detail = invoice.append("items", billing_item(row))
        set_dimension(source, invoice, src_child=row)
        set_dimension(source, invoice, src_child=row, tr_child=detail)
    invoice.set_taxes()
    invoice.set_missing_values()
    invoice.calculate_taxes_and_totals()
    # Native create permissions and validation apply; never submit here.
    invoice.insert()
    for row in selected:
        row.invoice = invoice.name
    source.save()
    frappe.msgprint(_("Draft Sales Invoice {0} created.").format(invoice.name), alert=True)
    return invoice
