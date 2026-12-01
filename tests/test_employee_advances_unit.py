"""Isolated regression tests; run without Bench: python -m unittest discover -s tests.

These exercise service decisions, not native GL posting or MariaDB row locking.
The manual/integration checks in docs/EMPLOYEE_ADVANCES.md remain required.
"""
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class Record(dict):
    def __getattr__(self, key):
        return self.get(key)

    def __setattr__(self, key, value):
        self[key] = value

    def is_new(self):
        return not self.get("name")

    def check_permission(self, *args):
        pass


class ValidationError(Exception):
    pass


class AdvanceTests(unittest.TestCase):
    def setUp(self):
        self.row = Record(name="FRD-test", parent="TRIP-test", parenttype="Trips",
            parentfield="requested_fund_accounts_table", fund_type="Employee Advance",
            party_type="Employee", party="EMP-test", request_currency="TZS", request_amount=250000,
            request_status="Requested", payable_account="Bank-TZ", cost_center="Main-TZ")
        self.trip = Record(name="TRIP-test", company="Company-TZ", manifest="MAN-test", docstatus=0)
        self.trip.add_comment = Mock()
        self.request = Record(name="REQ-test", company="Company-TZ", reference_doctype="Trips",
            reference_docname=self.trip.name)
        self.employee = Record(name="EMP-test", employee_name="Driver", company="Company-TZ", status="Active")
        self.account = Record(name="Advances-TZ", company="Company-TZ", root_type="Asset",
            account_type="Receivable", account_currency="TZS", is_group=0, disabled=0)
        self.bank = Record(name="Bank-TZ", company="Company-TZ", root_type="Asset",
            account_type="Bank", account_currency="TZS", is_group=0, disabled=0)
        self.company = Record(name="Company-TZ", default_currency="TZS", is_group=0,
            default_employee_advance_account="Advances-TZ", cost_center="Main-TZ")
        self.records = {
            ("Trips", self.trip.name): self.trip,
            ("Requested Payment", self.request.name): self.request,
            ("Requested Fund Details", self.row.name): self.row,
            ("Employee", self.employee.name): self.employee,
            ("Company", self.company.name): self.company,
            ("Account", self.account.name): self.account,
            ("Account", self.bank.name): self.bank,
        }
        self.created = []
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.session = Record(user="approver@example.test")
        frappe.PermissionError = PermissionError
        frappe.DoesNotExistError = LookupError
        frappe.throw = lambda message, exc=ValidationError: self.fail_with(message, exc)
        frappe.whitelist = lambda *a, **k: lambda fn: fn
        frappe.get_roles = lambda: ["Expense Approver"]
        frappe.only_for = Mock()
        frappe.get_doc = lambda dt, name, **kwargs: self.records[(dt, name)]
        frappe.get_cached_value = lambda dt, name, field: self.records[(dt, name)].get(field)
        frappe.get_all = lambda *a, **k: [self.row]
        frappe.db = Mock()
        frappe.db.exists.return_value = False
        frappe.db.set_value.side_effect = self.set_value
        frappe.db.get_value.side_effect = self.get_value
        frappe.db.get_values.side_effect = lambda *args, **kwargs: [self.row]
        frappe.new_doc = self.new_doc
        utils = types.ModuleType("frappe.utils")
        utils.flt = lambda value, precision=None: round(float(value or 0), precision) if precision is not None else float(value or 0)
        utils.nowdate = lambda: "2026-11-30"
        utils.now_datetime = lambda: "2026-11-30 12:00:00"
        dimension = types.ModuleType("vsd_fleet_ms.utils.dimension")
        dimension.set_dimension = lambda *a, **k: None
        self.modules = patch.dict(sys.modules, {"frappe": frappe, "frappe.utils": utils,
            "vsd_fleet_ms.utils.dimension": dimension})
        self.modules.start()
        path = Path(__file__).parents[1] / "vsd_fleet_ms/employee_advances.py"
        spec = importlib.util.spec_from_file_location("advance_service_under_test", path)
        self.service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.service)
        self.service.lock_source = Mock(return_value=(self.row, self.trip, self.request))
        self.frappe = frappe

    def tearDown(self):
        self.modules.stop()

    @staticmethod
    def fail_with(message, exc):
        raise exc(message)

    def set_value(self, dt, name, field, value=None):
        record = self.records[(dt, name)]
        record.update(field if isinstance(field, dict) else {field: value})

    def get_value(self, dt, name, field, **kwargs):
        return self.records.get((dt, name), {}).get(field)

    def new_doc(self, dt):
        obj = Record(doctype=dt)
        def insert():
            obj.name = f"{dt}-{len(self.created) + 1}"
            obj.docstatus = 0
            self.records[(dt, obj.name)] = obj
            self.created.append(obj)
            if dt == "Employee Advance":
                obj.paid_amount = obj.claimed_amount = obj.return_amount = 0
            if dt == "Journal Entry":
                obj.accounts = [Record(r, account_currency="TZS") for r in obj.accounts]
            return obj
        def submit():
            obj.docstatus = 1
            obj.status = "Unpaid"
        obj.insert, obj.submit = insert, submit
        return obj

    def approved(self):
        self.service.approve(self.row.name)
        return self.records[("Employee Advance", self.row.employee_advance)]

    def test_repeated_approval_creates_one_native_advance(self):
        first = self.approved()
        result = self.service.approve(self.row.name)
        self.assertEqual(result["employee_advance"], first.name)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(first.docstatus, 1)
        self.assertEqual(first.company, self.trip.company)
        self.assertEqual(self.row.approved_by, "approver@example.test")

    def test_disbursement_creates_one_draft_with_native_party_and_reference(self):
        advance = self.approved()
        self.frappe.db.exists.side_effect = lambda dt, filters: dt == "Cost Center"
        journal = self.service.disburse(self.row.name)
        self.assertEqual(journal.docstatus, 0)
        self.assertEqual(journal.accounts[0].reference_name, advance.name)
        self.assertEqual(journal.accounts[0].is_advance, "Yes")
        self.assertEqual(journal.accounts[0].party, self.employee.name)
        self.assertEqual(journal.accounts[0].debit_in_account_currency, 250000)
        self.assertEqual(journal.accounts[1].credit_in_account_currency, 250000)
        self.assertEqual(self.service.disburse(self.row.name).name, journal.name)
        self.assertEqual(len(self.created), 2)

    def test_draft_and_cancelled_journals_do_not_mark_request_paid(self):
        self.approved()
        self.row.journal_entry = "JE-test"
        journal = Record(name="JE-test", docstatus=0)
        self.records[("Journal Entry", journal.name)] = journal
        self.assertEqual(self.service.get_summary(self.request)["payment_status"], "Waiting Payment")
        journal.docstatus = 1
        self.assertEqual(self.service.get_summary(self.request)["payment_status"], "Paid")
        journal.docstatus = 2
        self.assertEqual(self.service.get_summary(self.request)["payment_status"], "Waiting Payment")

    def test_cross_company_employee_rejected_before_creation(self):
        self.employee.company = "Another-company"
        with self.assertRaises(ValidationError):
            self.service.approve(self.row.name)
        self.assertEqual(self.created, [])

    def test_foreign_currency_rejected_before_creation(self):
        self.row.request_currency = "USD"
        with self.assertRaises(ValidationError):
            self.service.approve(self.row.name)
        self.assertEqual(self.created, [])

    def test_non_employee_advance_rejected(self):
        self.row.party_type = "Supplier"
        with self.assertRaises(ValidationError):
            self.service.approve(self.row.name)

    def test_guest_or_non_approver_cannot_approve(self):
        self.frappe.session.user = "Guest"
        with self.assertRaises(PermissionError):
            self.service.approve(self.row.name)
        self.frappe.session.user = "requester@example.test"
        self.frappe.get_roles = lambda: ["Employee"]
        with self.assertRaises(PermissionError):
            self.service.approve(self.row.name)

    def test_existing_journal_requires_adoption(self):
        self.row.journal_entry = "Legacy-JE"
        with self.assertRaisesRegex(ValidationError, "Adopt"):
            self.service.approve(self.row.name)
        self.assertEqual(self.created, [])

    def test_already_paid_advance_cannot_receive_second_disbursement(self):
        self.approved().paid_amount = 250000
        with self.assertRaisesRegex(ValidationError, "financial activity"):
            self.service.disburse(self.row.name)
        self.assertEqual(len(self.created), 1)

    def test_changed_amount_rejected_on_retry(self):
        self.approved()
        self.row.request_amount = 500000
        with self.assertRaises(ValidationError):
            self.service.approve(self.row.name)

    def test_cancelled_advance_does_not_create_replacement_on_retry(self):
        self.approved().docstatus = 2
        with self.assertRaises(ValidationError):
            self.service.approve(self.row.name)
        self.assertEqual(len(self.created), 1)

    def test_rejection_requires_native_cancellation(self):
        advance = self.approved()
        with self.assertRaises(ValidationError):
            self.service.reject(self.row.name)
        advance.docstatus = 2
        self.service.reject(self.row.name)
        self.assertEqual(self.row.request_status, "Rejected")
        self.assertIsNone(self.row.employee_advance)
        self.assertEqual(advance.fleet_fund_row, self.row.name)
        self.trip.add_comment.assert_called_once()

    def prepared_journal(self):
        self.approved()
        self.frappe.db.exists.side_effect = lambda dt, filters: dt == "Cost Center"
        return self.service.disburse(self.row.name)

    def test_journal_reference_cannot_be_changed(self):
        journal = self.prepared_journal()
        journal.accounts[0].reference_name = "Another-advance"
        with self.assertRaises(ValidationError):
            self.service.validate_journal(journal)

    def test_same_currency_exchange_rate_cannot_be_inflated(self):
        journal = self.prepared_journal()
        journal.accounts[0].exchange_rate = 2
        journal.accounts[1].exchange_rate = 2
        with self.assertRaises(ValidationError):
            self.service.validate_journal(journal)

    def test_cancelled_journal_retry_does_not_create_replacement(self):
        journal = self.prepared_journal()
        journal.docstatus = 2
        with self.assertRaises(ValidationError):
            self.service.disburse(self.row.name)
        self.assertEqual(len(self.created), 2)

    def test_advance_cannot_be_cancelled_while_journal_is_active(self):
        journal = self.prepared_journal()
        advance = self.records[("Employee Advance", self.row.employee_advance)]
        with self.assertRaises(ValidationError):
            self.service.before_cancel_advance(advance)
        journal.docstatus = 2
        self.service.before_cancel_advance(advance)

    def test_adoption_links_existing_records_without_creating_payment(self):
        journal = self.prepared_journal()
        advance = self.records[("Employee Advance", self.row.employee_advance)]
        journal.docstatus = 1
        advance.paid_amount = 250000
        # Model the existing manually corrected payment, before integration metadata.
        self.row.fund_type, self.row.employee_advance = "Expense", None
        advance.fleet_fund_row = journal.fleet_fund_row = None
        self.trip.add_comment = Mock()
        result = self.service.adopt_existing(self.request.name, self.row.name, advance.name, journal.name)
        self.assertFalse(result["ledger_changed"])
        self.assertEqual(len(self.created), 2)
        self.assertEqual(self.row.employee_advance, advance.name)
        self.assertEqual(self.row.journal_entry, journal.name)

    def test_new_pending_row_can_be_added_beside_an_adopted_paid_row(self):
        self.row.update(employee_advance="EA-paid", journal_entry="JE-paid", request_status="Approved")
        existing = Record(self.row)
        existing.request_amount = "250000.000"
        pending = Record(self.row)
        pending.update(name="new-fund-row", employee_advance="", journal_entry="",
                       request_status="Requested", request_amount=100)
        self.trip[self.service.FUND_TABLE] = [existing, pending]
        self.service.guard_trip(self.trip)
        self.assertEqual(existing.employee_advance, "EA-paid")
        self.assertEqual(pending.request_amount, 100)

    def test_real_changes_to_approved_classification_still_blocked(self):
        self.row.update(employee_advance="EA-paid", journal_entry="JE-paid", request_status="Approved")
        existing = Record(self.row)
        existing.fund_type = "Expense"
        self.trip[self.service.FUND_TABLE] = [existing]
        with self.assertRaisesRegex(ValidationError, "fund_type"):
            self.service.guard_trip(self.trip)

    def test_explicit_fund_type_is_not_refetched_from_the_expense_master(self):
        path = Path(__file__).parents[1] / "vsd_fleet_ms/vsd_fleet_ms/doctype/requested_fund_details/requested_fund_details.json"
        metadata = json.loads(path.read_text())
        field = next(f for f in metadata["fields"] if f["fieldname"] == "fund_type")
        self.assertNotIn("fetch_from", field)

    def test_cancelled_documents_are_retained_and_active_links_cleared_on_reject(self):
        journal = self.prepared_journal()
        advance = self.records[("Employee Advance", self.row.employee_advance)]
        advance.docstatus = journal.docstatus = 2
        self.service.reject(self.row.name)
        self.assertIsNone(self.row.employee_advance)
        self.assertIsNone(self.row.journal_entry)
        self.assertEqual(advance.fleet_fund_row, self.row.name)
        self.assertEqual(journal.fleet_fund_row, self.row.name)
        self.assertEqual(len(self.created), 2)

    def test_trip_stays_editable_after_rejecting_a_cancelled_advance(self):
        advance = self.approved()
        advance.docstatus = 2
        self.service.reject(self.row.name)
        self.frappe.db.exists.side_effect = lambda dt, filters: dt == "Employee Advance"
        self.trip[self.service.FUND_TABLE] = [Record(self.row)]
        self.service.guard_trip(self.trip)

    def test_rejected_historical_fund_cannot_be_repurposed(self):
        advance = self.approved()
        advance.docstatus = 2
        self.service.reject(self.row.name)
        self.frappe.db.exists.side_effect = lambda dt, filters: dt == "Employee Advance"
        edited = Record(self.row)
        edited.fund_type = "Expense"
        self.trip[self.service.FUND_TABLE] = [edited]
        with self.assertRaises(ValidationError):
            self.service.guard_trip(self.trip)


if __name__ == "__main__":
    unittest.main()
