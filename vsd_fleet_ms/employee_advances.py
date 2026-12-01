"""Native HRMS advances for explicitly classified Trips fund rows.

No commits here: approval, creation and source links share the request transaction.
Only same-currency advances are supported; FX needs a separate, explicit design.
"""

import frappe
from frappe import _
from frappe.utils import flt, nowdate, now_datetime

ADVANCE = "Employee Advance"
SOURCE = "Requested Fund Details"
FUND_TABLE = "requested_fund_accounts_table"
PENDING = ("open", "Requested", "Recommended", "Pre-Approved")


def is_advance(row):
    return row.get("fund_type") == ADVANCE or bool(row.get("employee_advance"))


def require_user():
    if frappe.session.user == "Guest":
        frappe.throw(_("Sign in to process fund requests."), frappe.PermissionError)


def lock_source(name):
    require_user()
    if not frappe.db.sql(
        "select name from `tabRequested Fund Details` where name=%s for update", (name,)
    ):
        frappe.throw(_("Fund row not found."), frappe.DoesNotExistError)
    row = frappe.get_doc(SOURCE, name, for_update=True)
    if row.parenttype != "Trips" or row.parentfield != FUND_TABLE:
        frappe.throw(_("Employee advances are supported only for Trips fund rows."))
    trip = frappe.get_doc("Trips", row.parent)
    trip.check_permission("read")
    if trip.docstatus == 2:
        frappe.throw(_("The trip is cancelled."))
    request_name = frappe.db.get_value(
        "Requested Payment", {"reference_doctype": "Trips", "reference_docname": trip.name}, "name"
    )
    if not request_name:
        frappe.throw(_("Create the trip's Requested Payment first."))
    request = frappe.get_doc("Requested Payment", request_name)
    request.check_permission("write")
    if request.company != trip.company:
        frappe.throw(_("Trip and Requested Payment companies must match."))
    return row, trip, request


def require_approver():
    require_user()
    if not set(frappe.get_roles()) & {"Expense Approver", "System Manager"}:
        frappe.throw(_("Expense Approver permission is required."), frappe.PermissionError)


def validate_context(row, trip):
    if row.party_type != "Employee" or not row.party:
        frappe.throw(_("Employee Advance requires Party Type Employee and an Employee."))
    employee = frappe.get_doc("Employee", row.party)
    employee.check_permission("read")
    company = frappe.get_doc("Company", trip.company)
    if company.is_group or employee.company != company.name or employee.status != "Active":
        frappe.throw(_("Select an active employee belonging to the trip's non-group company."))
    if flt(row.request_amount) <= 0:
        frappe.throw(_("Advance amount must be greater than zero."))
    if row.request_currency != company.default_currency:
        frappe.throw(_("Automated trip advances currently require the company's currency."))
    account_name = company.default_employee_advance_account
    if not account_name:
        frappe.throw(_("Set the company's Default Employee Advance Account first."))
    account = frappe.get_doc("Account", account_name)
    if (
        account.company != company.name or account.is_group or account.disabled
        or account.root_type != "Asset" or account.account_type != "Receivable"
        or account.account_currency != row.request_currency
    ):
        frappe.throw(_("Employee advance account must be an enabled Receivable asset in the same company and currency."))
    return employee, account


def validate_linked_advance(advance, row, trip):
    if (
        advance.docstatus != 1 or advance.company != trip.company
        or advance.employee != row.party or advance.currency != row.request_currency
        or flt(advance.advance_amount, 6) != flt(row.request_amount, 6)
        or advance.get("fleet_fund_row") != row.name
    ):
        frappe.throw(_("Linked advance differs from this approved fund row, or is not submitted. Review it before proceeding."))


def approve(row_name):
    require_approver()
    row, trip, request = lock_source(row_name)
    if not is_advance(row):
        frappe.throw(_("This is not an Employee Advance row."))
    employee, account = validate_context(row, trip)
    if row.request_status not in (*PENDING, "Approved"):
        frappe.throw(_("Only pending or already approved fund rows can be approved."))
    if row.employee_advance:
        advance = frappe.get_doc(ADVANCE, row.employee_advance, for_update=True)
        validate_linked_advance(advance, row, trip)
    else:
        if row.journal_entry:
            frappe.throw(_("A journal is already linked. Adopt the existing advance and journal instead of creating another payment."))
        if frappe.db.exists(ADVANCE, {"fleet_fund_row": row.name}):
            frappe.throw(_("An advance already references this fund row. Review the existing link."))
        advance = frappe.new_doc(ADVANCE)
        advance.update({
            "employee": employee.name, "employee_name": employee.employee_name,
            "department": employee.department, "company": trip.company,
            "posting_date": nowdate(), "currency": row.request_currency, "exchange_rate": 1,
            "advance_amount": row.request_amount, "advance_account": account.name,
            "purpose": _("Trip advance for {0}, manifest {1}, request {2}, fund {3}. {4}").format(
                trip.name, trip.manifest or "", request.name, row.name,
                row.request_description or row.expense_type or ""
            ),
            "fleet_fund_row": row.name, "fleet_trip": trip.name,
            "fleet_requested_payment": request.name,
        })
        # Native create/submit permissions and validations remain in force.
        advance.insert()
        advance.submit()
        frappe.db.set_value(SOURCE, row.name, "employee_advance", advance.name)
    if row.request_status != "Approved":
        frappe.db.set_value(SOURCE, row.name, {
            "request_status": "Approved", "approved_by": frappe.session.user,
            "approved_date": nowdate(), "approved_on": now_datetime(),
        })
    sync_request(request)
    return {"employee_advance": advance.name, "status": advance.status}


def disburse(row_name):
    row, trip, request = lock_source(row_name)
    if not is_advance(row) or row.request_status != "Approved" or not row.employee_advance:
        frappe.throw(_("Approve this Employee Advance request before disbursement."))
    _employee, account = validate_context(row, trip)
    advance = frappe.get_doc(ADVANCE, row.employee_advance, for_update=True)
    validate_linked_advance(advance, row, trip)
    if advance.advance_account != account.name:
        frappe.throw(_("The company's advance account changed. Review the existing advance."))
    if row.journal_entry:
        journal = frappe.get_doc("Journal Entry", row.journal_entry, for_update=True)
        journal.check_permission("read")
        if journal.docstatus == 2:
            frappe.throw(_("The linked journal was cancelled. Review the cancellation; a replacement is not created automatically."))
        validate_journal(journal)
        return journal
    if flt(advance.paid_amount) or flt(advance.claimed_amount) or flt(advance.return_amount):
        frappe.throw(_("This advance already has financial activity. Review its payments instead of paying again."))
    if frappe.db.exists("Journal Entry", {"fleet_fund_row": row.name}):
        frappe.throw(_("A journal already references this fund row. Review the existing link."))
    bank = frappe.get_doc("Account", row.payable_account)
    if (
        bank.company != trip.company or bank.is_group or bank.disabled
        or bank.root_type != "Asset" or bank.account_type not in ("Bank", "Cash")
        or bank.account_currency != row.request_currency
    ):
        frappe.throw(_("Select an enabled bank/cash account in the trip's company and currency."))
    cost_center = row.cost_center or frappe.get_cached_value("Company", trip.company, "cost_center")
    if not cost_center or not frappe.db.exists("Cost Center", {
        "name": cost_center, "company": trip.company, "is_group": 0
    }):
        frappe.throw(_("Set a valid company cost center first."))
    journal = frappe.new_doc("Journal Entry")
    journal.update({
        "company": trip.company, "posting_date": nowdate(), "voucher_type": "Journal Entry",
        "fleet_fund_row": row.name,
        "user_remark": _("Trip {0}; Requested Payment {1}; fund {2}; Employee Advance {3}").format(
            trip.name, request.name, row.name, advance.name
        ),
        "accounts": [
            {"account": account.name, "party_type": "Employee", "party": row.party,
             "debit_in_account_currency": row.request_amount, "exchange_rate": 1,
             "reference_type": ADVANCE, "reference_name": advance.name,
             "is_advance": "Yes", "cost_center": cost_center},
            {"account": bank.name, "credit_in_account_currency": row.request_amount,
             "exchange_rate": 1, "cost_center": cost_center},
        ],
    })
    from vsd_fleet_ms.utils.dimension import set_dimension
    set_dimension(trip, journal)
    for journal_row in journal.accounts:
        set_dimension(trip, journal, tr_child=journal_row)
    journal.insert()
    # Always Draft for employee advances, irrespective of the legacy auto-submit setting.
    frappe.db.set_value(SOURCE, row.name, "journal_entry", journal.name)
    sync_request(request)
    return journal


def validate_journal(doc, method=None):
    old_source = None if doc.is_new() else frappe.db.get_value("Journal Entry", doc.name, "fleet_fund_row")
    if old_source and doc.get("fleet_fund_row") != old_source:
        frappe.throw(_("The journal's Fleet Fund Row cannot be changed or removed."))
    if not doc.get("fleet_fund_row"):
        return
    row, trip, _request = lock_source(doc.fleet_fund_row)
    if not is_advance(row) or row.request_status != "Approved":
        frappe.throw(_("This journal requires an approved Employee Advance fund row."))
    advance = frappe.get_doc(ADVANCE, row.employee_advance, for_update=True)
    validate_linked_advance(advance, row, trip)
    if row.journal_entry and row.journal_entry != doc.name:
        frappe.throw(_("Another journal is linked to this fund row."))
    if doc.company != trip.company or len(doc.accounts) != 2:
        frappe.throw(_("An advance journal must contain the matching company and exactly two account rows."))
    debit, credit = doc.accounts
    if (
        debit.account != advance.advance_account or debit.party_type != "Employee"
        or debit.party != row.party or debit.reference_type != ADVANCE
        or debit.reference_name != advance.name or debit.is_advance != "Yes"
        or flt(debit.debit_in_account_currency, 6) != flt(row.request_amount, 6)
        or flt(debit.credit_in_account_currency) or credit.account != row.payable_account
        or flt(credit.credit_in_account_currency, 6) != flt(row.request_amount, 6)
        or flt(credit.debit_in_account_currency) or credit.party_type or credit.party
        or flt(debit.exchange_rate) != 1 or flt(credit.exchange_rate) != 1
        or debit.account_currency != row.request_currency or credit.account_currency != row.request_currency
    ):
        frappe.throw(_("Journal accounts, amount, employee or advance reference differ from the approved fund row."))


def journal_event(doc, method=None):
    if doc.get("fleet_fund_row"):
        _row, _trip, request = lock_source(doc.fleet_fund_row)
        sync_request(request)


def block_journal_delete(doc, method=None):
    if doc.get("fleet_fund_row"):
        row, trip, request = lock_source(doc.fleet_fund_row)
        if doc.docstatus != 0:
            frappe.throw(_("Retain submitted/cancelled journals for audit history."))
        if row.journal_entry == doc.name:
            frappe.db.set_value(SOURCE, row.name, "journal_entry", None)
            trip.add_comment("Comment", _("Unposted advance journal {0} deleted for fund {1}.").format(doc.name, row.name))
            sync_request(request)


def validate_advance(doc, method=None):
    old_source = None if doc.is_new() else frappe.db.get_value(ADVANCE, doc.name, "fleet_fund_row")
    if old_source and doc.get("fleet_fund_row") != old_source:
        frappe.throw(_("The advance's Fleet Fund Row cannot be changed or removed."))
    if not doc.get("fleet_fund_row"):
        return
    row, trip, request = lock_source(doc.fleet_fund_row)
    _employee, account = validate_context(row, trip)
    if (
        doc.employee != row.party or doc.company != trip.company
        or doc.currency != row.request_currency or doc.advance_account != account.name
        or flt(doc.advance_amount, 6) != flt(row.request_amount, 6)
        or doc.fleet_trip != trip.name or doc.fleet_requested_payment != request.name
        or (row.employee_advance and row.employee_advance != doc.name)
    ):
        frappe.throw(_("Employee Advance differs from its Fleet fund request."))


def before_cancel_advance(doc, method=None):
    if doc.get("fleet_fund_row"):
        row, _trip, _request = lock_source(doc.fleet_fund_row)
        if row.journal_entry and frappe.db.get_value("Journal Entry", row.journal_entry, "docstatus") != 2:
            frappe.throw(_("Delete the unposted Draft JE, or cancel the submitted JE, before cancelling this advance."))


def block_advance_delete(doc, method=None):
    if doc.get("fleet_fund_row"):
        frappe.throw(_("Retain the linked Employee Advance for audit history; use native cancellation."))


def reject(row_name):
    require_approver()
    row, trip, request = lock_source(row_name)
    if row.employee_advance:
        advance = frappe.get_doc(ADVANCE, row.employee_advance, for_update=True)
        if advance.docstatus != 2:
            frappe.throw(_("Cancel the linked journal/payment and Employee Advance before rejecting this fund row."))
    if row.journal_entry and frappe.db.get_value("Journal Entry", row.journal_entry, "docstatus") != 2:
        frappe.throw(_("Cancel the linked journal before rejecting this fund row."))
    cancelled_advance, cancelled_journal = row.employee_advance, row.journal_entry
    if cancelled_advance or cancelled_journal:
        # Frappe rejects cancelled Link targets on subsequent saves of a
        # submittable Trip. Keep native documents/back-references and a comment,
        # rather than leaving invalid active links on the Trip child row.
        trip.add_comment("Comment", _(
            "Fund {0} rejected after native cancellation. Employee Advance: {1}; Journal Entry: {2}. "
            "Cancelled documents are retained; active fund links cleared."
        ).format(row.name, cancelled_advance or "-", cancelled_journal or "-"))
    frappe.db.set_value(SOURCE, row.name, {
        "request_status": "Rejected", "approved_by": frappe.session.user, "approved_date": nowdate(),
        "employee_advance": None, "journal_entry": None,
    })
    sync_request(request)
    return "Request Updated"


def guard_trip(doc, method=None):
    """Approved financial instructions and generated links cannot be edited away."""
    old_rows = {r.name: r for r in frappe.get_all(SOURCE, filters={
        "parent": doc.name, "parenttype": "Trips", "parentfield": FUND_TABLE
    }, fields=["*"])} if not doc.is_new() else {}
    current = {r.name: r for r in doc.get(FUND_TABLE) or []}
    protected = ("fund_type", "party_type", "party", "request_amount", "request_currency",
                 "payable_account", "employee_advance", "journal_entry", "request_status")
    for name, old in old_rows.items():
        if not is_advance(old):
            # Do not silently convert a historical expense journal into an advance.
            if name in current and is_advance(current[name]) and (old.journal_entry or old.request_status == "Approved"):
                frappe.throw(_("Use the reviewed adoption action for an existing approved/posted fund row."))
            continue
        historical_advance = old.request_status == "Rejected" and frappe.db.exists(ADVANCE, {"fleet_fund_row": old.name})
        if old.request_status == "Approved" or old.employee_advance or old.journal_entry or historical_advance:
            row = current.get(name)
            if not row or doc.company != frappe.db.get_value("Trips", doc.name, "company"):
                frappe.throw(_("A linked advance fund row cannot be removed or moved to another company."))
            def comparable(record, key):
                value = record.get(key)
                return flt(value, 6) if key == "request_amount" else (value or None)

            changed = [k for k in protected if comparable(row, k) != comparable(old, k)]
            if changed:
                frappe.throw(_(
                    "Approved advance row {0} cannot be edited. Changed fields: {1}. "
                    "Refresh the trip if its saved links were updated in another session."
                ).format(old.name, ", ".join(changed)))
    for row in current.values():
        if not is_advance(row):
            continue
        if row.name not in old_rows and (row.employee_advance or row.journal_entry or row.request_status == "Approved"):
            frappe.throw(_("New advance rows must be pending and have no generated links."))
        _employee, account = validate_context(row, doc)
        # Preserve the existing mandatory source-account contract for all other
        # callers. For new advances with no budget account, fill the native asset.
        if not row.expense_account:
            row.expense_account = account.name
            row.expense_account_currency = account.account_currency


def block_trip_removal(doc, method=None):
    for row in doc.get(FUND_TABLE) or []:
        if is_advance(row) and (
            row.employee_advance or row.journal_entry or frappe.db.exists(ADVANCE, {"fleet_fund_row": row.name})
        ):
            if method == "on_trash":
                frappe.throw(_("Retain the trip and its linked advance history; do not delete it."))
            active_advance = row.employee_advance and frappe.db.get_value(ADVANCE, row.employee_advance, "docstatus") != 2
            active_journal = row.journal_entry and frappe.db.get_value("Journal Entry", row.journal_entry, "docstatus") != 2
            if active_advance or active_journal:
                frappe.throw(_("Cancel the native financial documents before cancelling this trip."))


def get_summary(request, *, current_read=False):
    filters = {"parent": request.reference_docname, "parenttype": request.reference_doctype}
    fields = ["name", "fund_type", "employee_advance", "journal_entry", "request_status",
              "request_currency", "request_amount"]
    # A retry may have established a repeatable-read snapshot before waiting on
    # the source lock. Use current reads for writes, not that older snapshot.
    rows = (frappe.db.get_values(SOURCE, filters, fields, as_dict=True, for_update=True)
            if current_read else frappe.get_all(SOURCE, filters=filters, fields=fields))
    enabled = any(is_advance(r) for r in rows)
    pending = any(r.request_status in PENDING for r in rows)
    approved = [r for r in rows if r.request_status in ("Approved", "Accounts Approved")]
    totals = {"requested": {}, "approved": {}, "paid": {}}
    for row in rows:
        key = "requested" if row.request_status in PENDING else "approved"
        if key == "approved" and row not in approved:
            continue
        currency = row.request_currency
        totals[key][currency] = totals[key].get(currency, 0) + flt(row.request_amount)
        if row in approved and row.journal_entry:
            posted = frappe.db.get_value("Journal Entry", row.journal_entry, "docstatus", for_update=current_read) == 1
            if posted:
                totals["paid"][currency] = totals["paid"].get(currency, 0) + flt(row.request_amount)
    fully_paid = bool(approved) and totals["approved"] == totals["paid"] and not pending
    # A zero-amount or rejected-only request is not labelled Paid.
    return {
        "enabled": enabled, "totals": totals,
        "approval_status": "Waiting Approval" if pending else "Processed",
        "payment_status": "Paid" if fully_paid else ("Waiting Approval" if pending else "Waiting Payment"),
    }


def sync_request(request):
    summary = get_summary(request, current_read=True)
    if summary["enabled"]:
        frappe.db.set_value("Requested Payment", request.name, {
            "approval_status": summary["approval_status"], "payment_status": summary["payment_status"]
        })
    return summary


@frappe.whitelist()
def adopt_existing(requested_payment_name, fund_row, employee_advance_name, journal_entry_name):
    """Link a reviewed existing native payment; never create or change ledger entries."""
    frappe.only_for("System Manager")
    row, trip, request = lock_source(fund_row)
    if request.name != requested_payment_name or row.request_status != "Approved":
        frappe.throw(_("Select this trip's approved fund row and Requested Payment."))
    if row.employee_advance or row.get("fund_type") == ADVANCE:
        frappe.throw(_("This row is already classified/linked. Review its existing documents."))
    if row.journal_entry != journal_entry_name:
        frappe.throw(_("The journal is not the one already linked to this fund row."))
    advance = frappe.get_doc(ADVANCE, employee_advance_name)
    journal = frappe.get_doc("Journal Entry", journal_entry_name)
    advance.check_permission("write")
    journal.check_permission("write")
    _employee, account = validate_context(row, trip)
    if advance.get("fleet_fund_row") or journal.get("fleet_fund_row"):
        frappe.throw(_("One of the financial documents is already adopted."))
    if (
        advance.docstatus != 1 or journal.docstatus != 1
        or advance.company != trip.company or advance.employee != row.party
        or advance.currency != row.request_currency or advance.advance_account != account.name
        or flt(advance.advance_amount, 6) != flt(row.request_amount, 6)
        or flt(advance.paid_amount, 6) != flt(row.request_amount, 6)
    ):
        frappe.throw(_("Adoption requires the matching submitted, fully paid advance and submitted journal."))
    # Only metadata links change; accounting rows/docstatus are never edited here.
    frappe.db.set_value(SOURCE, row.name, {"fund_type": ADVANCE, "employee_advance": advance.name})
    frappe.db.set_value(ADVANCE, advance.name, {
        "fleet_fund_row": row.name, "fleet_trip": trip.name, "fleet_requested_payment": request.name
    })
    journal.fleet_fund_row = row.name
    validate_journal(journal)
    frappe.db.set_value("Journal Entry", journal.name, "fleet_fund_row", row.name)
    trip.add_comment("Comment", _("Existing advance {0} and journal {1} adopted for fund {2}.").format(
        advance.name, journal.name, row.name
    ))
    sync_request(request)
    return {"employee_advance": advance.name, "journal_entry": journal.name, "ledger_changed": False}


def setup_fields():
    """Idempotent migration; native doctypes are extended without editing HRMS/ERPNext."""
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
    fields = {}
    for doctype in (ADVANCE, "Journal Entry"):
        if not frappe.db.exists("DocType", doctype):
            continue
        fields[doctype] = [{
            "fieldname": "fleet_fund_row", "label": "Fleet Fund Row", "fieldtype": "Data",
            "read_only": 1, "allow_on_submit": 1, "no_copy": 1, "unique": 1,
            "module": "VSD Fleet MS",
        }]
    if ADVANCE in fields:
        fields[ADVANCE].extend([
            {"fieldname": "fleet_trip", "label": "Fleet Trip", "fieldtype": "Link", "options": "Trips",
             "read_only": 1, "allow_on_submit": 1, "no_copy": 1, "module": "VSD Fleet MS"},
            {"fieldname": "fleet_requested_payment", "label": "Fleet Requested Payment", "fieldtype": "Link",
             "options": "Requested Payment", "read_only": 1, "allow_on_submit": 1, "no_copy": 1, "module": "VSD Fleet MS"},
        ])
    create_custom_fields(fields)
