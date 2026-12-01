"""Company-currency fuel requests sourced from persisted Trips records.

No automatic conversion or repair of saved prices. Existing pending POC data
can be corrected explicitly with repair_pending_request after checking inputs.
"""
import frappe
from frappe import _
from frappe.utils import flt, nowdate


def company_currency(trip):
    company = frappe.get_doc("Company", trip.company)
    if company.is_group or not company.default_currency:
        frappe.throw(_("Fuel requests require an operating company with a currency."))
    return company.default_currency


def prepare_rows(trip):
    rows = trip.get("fuel_request_history") or []
    if not rows:
        return
    currency = company_currency(trip)
    for row in rows:
        # Link fields can receive user defaults before validation. This read-only
        # field must instead default from the actual Trip for new fuel rows.
        if row.is_new():
            row.currency = currency
        if row.status in ("Open", "Requested"):
            if not row.currency:
                row.currency = currency
            row.total_cost = flt(flt(row.quantity) * flt(row.cost_per_litre), 6)


def validate_request(request, trip=None):
    if request.reference_doctype != "Trips":
        frappe.throw(_("This fuel workflow currently supports Trips only."))
    trip = trip or frappe.get_doc("Trips", request.reference_docname)
    if request.reference_docname != trip.name:
        frappe.throw(_("Fuel Request does not belong to this Trip."))
    if request.is_new():
        request.company = trip.company
    elif request.company != trip.company:
        frappe.throw(_("Fuel Request company must match its Trip. Correct the pending request before processing."))
    company_currency(trip)
    return trip


def _login():
    if frappe.session.user == "Guest":
        frappe.throw(_("Please sign in."), frappe.PermissionError)


def _lock_trip(name):
    _login()
    trip = frappe.get_doc("Trips", name, for_update=True)
    trip.check_permission("write")
    if trip.docstatus != 0 or trip.transporter_type != "In House":
        frappe.throw(_("Fuel processing requires an In House draft Trip."))
    return trip


def source_context(row_name):
    # Lock parent first, matching normal Trip saves. Re-read the child after the
    # lock, so retries never use values read before a concurrent approval/PO.
    source = frappe.db.get_value("Fuel Requests Table", row_name,
                                 ["parent", "parenttype", "parentfield"], as_dict=True)
    if not source or source.parenttype != "Trips" or source.parentfield != "fuel_request_history":
        frappe.throw(_("Fuel row does not belong to a main Trip fuel request."))
    trip = _lock_trip(source.parent)
    row = frappe.get_doc("Fuel Requests Table", row_name, for_update=True)
    if (row.parent, row.parenttype, row.parentfield) != (trip.name, "Trips", "fuel_request_history"):
        frappe.throw(_("Fuel row ownership has changed. Reload the Trip."))
    names = [record.name for record in frappe.db.get_values("Fuel Requests",
        {"reference_doctype": "Trips", "reference_docname": trip.name},
        "name", as_dict=True, for_update=True)]
    if len(names) != 1:
        frappe.throw(_("Expected exactly one Fuel Request for this Trip."))
    # FuelRequests has a custom load_from_db; acquire its lock explicitly.
    frappe.db.sql("SELECT name FROM `tabFuel Requests` WHERE name=%s FOR UPDATE", (names[0],))
    request = frappe.get_doc("Fuel Requests", names[0])
    request.check_permission("write")
    return trip, row, request


def validate_row(trip, row, request):
    validate_request(request, trip)
    if row.currency != company_currency(trip):
        frappe.throw(_("Fuel currency must match the Trip company currency before approval or purchase. No exchange-rate conversion is applied."))
    if flt(row.quantity) <= 0 or flt(row.cost_per_litre) <= 0:
        frappe.throw(_("Fuel quantity and cost per litre must be positive."))
    return flt(flt(row.quantity) * flt(row.cost_per_litre), 6)


def sync_status(trip, request):
    rows = frappe.db.get_values("Fuel Requests Table", {"parent": trip.name,
        "parenttype": "Trips", "parentfield": "fuel_request_history"},
        "status", as_dict=True, for_update=True)
    processed = sum(row.status in ("Approved", "Rejected") for row in rows)
    status = "Waiting Approval" if not processed else (
        "Fully Processed" if processed == len(rows) else "Partially Processed")
    frappe.db.set_value("Fuel Requests", request.name, "status", status)


def decide(row_name, status):
    if status not in ("Approved", "Rejected"):
        frappe.throw(_("Invalid fuel decision."))
    trip, row, request = source_context(row_name)
    validate_row(trip, row, request)
    if row.status == status:
        sync_status(trip, request)
        return "Request Updated"
    if row.status != "Requested" or row.purchase_order or row.receipt_date:
        frappe.throw(_("Only pending fuel rows without a purchase or receipt can be processed."))
    frappe.db.set_value("Fuel Requests Table", row.name, {"status": status,
        "approved_by": frappe.session.user, "approved_date": nowdate(),
        "total_cost": flt(flt(row.quantity) * flt(row.cost_per_litre), 6)})
    sync_status(trip, request)
    return "Request Updated"


def repair_pending_request(fuel_request_name, trip_name, row_name,
                           expected_company, expected_currency, currency,
                           expected_quantity, expected_rate):
    """Explicit input correction, NOT FX conversion; no linked PO or GL changed."""
    frappe.only_for("System Manager")
    trip, row, request = source_context(row_name)
    if trip.name != trip_name or request.name != fuel_request_name:
        frappe.throw(_("Fuel Request/Trip identity changed. Nothing changed."))
    rows = [record.name for record in frappe.db.get_values("Fuel Requests Table",
        {"parent": trip.name, "parenttype": "Trips", "parentfield": "fuel_request_history"},
        "name", as_dict=True, for_update=True)]
    if rows != [row.name]:
        frappe.throw(_("This correction requires exactly one pending fuel row."))
    if (request.company != expected_company or row.currency != expected_currency
        or currency != company_currency(trip)
        or row.status != "Requested" or request.status != "Waiting Approval"
        or row.purchase_order or row.receipt_date or row.receipt_time or row.received_by
        or row.approved_by or row.approved_date
        or flt(row.quantity) != flt(expected_quantity)
        or flt(row.cost_per_litre) != flt(expected_rate)):
        frappe.throw(_("Pending fuel inputs have changed or were processed. Nothing changed."))
    trip.add_comment("Comment", _("Pending fuel input correction for {0}: company {1} to {2}; currency {3} to {4}. Quantity {5} and rate {6} unchanged; this is not an FX conversion.").format(
        row.name, request.company, trip.company, row.currency, currency, row.quantity, row.cost_per_litre))
    frappe.db.set_value("Fuel Requests", request.name, "company", trip.company)
    frappe.db.set_value("Fuel Requests Table", row.name, {"currency": currency,
        "total_cost": flt(flt(row.quantity) * flt(row.cost_per_litre), 6)})
    return {"fuel_request": request.name, "company": trip.company,
            "fuel_row": row.name, "currency": currency, "quantity": row.quantity,
            "cost_per_litre": row.cost_per_litre,
            "total_cost": flt(flt(row.quantity) * flt(row.cost_per_litre), 6),
            "ledger_changed": False}


def create_purchase_order(trip_name, row_name):
    trip, row, request = source_context(row_name)
    if trip.name != trip_name:
        frappe.throw(_("Fuel row does not belong to this Trip."))
    validate_row(trip, row, request)
    if row.status != "Approved" or row.disbursement_type != "From Supplier":
        frappe.throw(_("Approve a From Supplier fuel row before creating a Purchase Order."))
    if row.purchase_order:
        purchase = frappe.get_doc("Purchase Order", row.purchase_order)
        purchase.check_permission("read")
        if (purchase.company != trip.company or purchase.currency != row.currency
                or purchase.supplier != row.supplier):
            frappe.throw(_("Linked Purchase Order company, currency or supplier does not match the fuel row."))
        if purchase.docstatus == 2:
            frappe.throw(_("The linked Purchase Order is cancelled; review it before replacing."))
        return purchase.name
    supplier = frappe.get_doc("Supplier", row.supplier)
    if supplier.disabled:
        frappe.throw(_("Select an enabled Supplier."))
    item = frappe.get_doc("Item", row.item_code)
    if item.disabled or not item.is_purchase_item:
        frappe.throw(_("Select an enabled purchase Item for fuel."))
    warehouse = frappe.db.get_value("Truck", trip.truck_number, "trans_ms_fuel_warehouse")
    if item.is_stock_item and not warehouse:
        frappe.throw(_("Set a Fuel Stock Warehouse on the Truck for a stock Item."))
    if warehouse and frappe.db.get_value("Warehouse", warehouse, "company") != trip.company:
        frappe.throw(_("Truck Fuel Warehouse must belong to the Trip company."))
    purchase = frappe.new_doc("Purchase Order")
    purchase.company, purchase.supplier, purchase.currency = trip.company, row.supplier, row.currency
    purchase.transaction_date = row.transaction_date or nowdate()
    purchase.schedule_date = purchase.transaction_date
    if warehouse:
        purchase.set_warehouse = warehouse
    detail = purchase.append("items", {"item_code": row.item_code,
        "qty": row.quantity, "rate": row.cost_per_litre,
        "schedule_date": purchase.schedule_date})
    detail.source_name = "fuel_requests"
    from vsd_fleet_ms.utils.dimension import set_dimension
    set_dimension(trip, purchase)
    set_dimension(trip, purchase, tr_child=detail)
    purchase.insert()
    frappe.db.set_value("Fuel Requests Table", row.name, "purchase_order", purchase.name)
    return purchase.name
