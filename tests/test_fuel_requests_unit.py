"""Isolated fuel workflow tests. Native Bench/PO validation remains a site check."""
import importlib.util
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
        return bool(self.get("__islocal")) or not self.name

    def check_permission(self, *args):
        pass


class FuelTests(unittest.TestCase):
    def setUp(self):
        self.row = Record(name="FUEL-1", parent="TRIP-1", parenttype="Trips",
            parentfield="fuel_request_history", currency="TZS", quantity=800,
            cost_per_litre=3000, total_cost=2400000, status="Requested",
            supplier="Supplier-TZ", item_code="Diesel", disbursement_type="From Supplier")
        self.trip = Record(name="TRIP-1", company="Company-TZ", docstatus=0,
            transporter_type="In House", truck_number="TRUCK-1", fuel_request_history=[self.row])
        self.trip.add_comment = Mock()
        self.request = Record(name="REQF-1", company="Company-TZ", status="Waiting Approval",
            reference_doctype="Trips", reference_docname=self.trip.name)
        self.company = Record(name="Company-TZ", is_group=0, default_currency="TZS")
        self.item = Record(name="Diesel", is_purchase_item=1, is_stock_item=0, disabled=0)
        self.records = {("Trips", self.trip.name): self.trip,
            ("Fuel Requests Table", self.row.name): self.row,
            ("Fuel Requests", self.request.name): self.request,
            ("Company", self.company.name): self.company,
            ("Supplier", self.row.supplier): Record(name=self.row.supplier, disabled=0),
            ("Item", self.item.name): self.item}
        self.created = []
        self.frappe = types.ModuleType("frappe")
        self.frappe._ = lambda text: text
        self.frappe.session = Record(user="Administrator")
        self.frappe.PermissionError = PermissionError
        self.frappe.only_for = Mock()
        self.frappe.throw = lambda message, exc=ValueError: self.fail_with(message, exc)
        self.frappe.db = Mock()
        self.frappe.db.get_value.side_effect = self.get_value
        self.frappe.db.get_values.side_effect = self.get_values
        self.frappe.db.set_value.side_effect = self.set_value
        self.frappe.get_doc = Mock(side_effect=lambda dt, name, **kw: self.records[(dt, name)])
        self.frappe.new_doc = self.new_doc
        utils = types.ModuleType("frappe.utils")
        utils.flt = lambda value, precision=None: round(float(value or 0), precision) if precision else float(value or 0)
        utils.nowdate = lambda: "2026-12-01"
        dimension = types.ModuleType("vsd_fleet_ms.utils.dimension")
        dimension.set_dimension = Mock()
        self.modules = patch.dict(sys.modules, {"frappe": self.frappe,
            "frappe.utils": utils, "vsd_fleet_ms.utils.dimension": dimension})
        self.modules.start()
        spec = importlib.util.spec_from_file_location("fuel_under_test",
            Path(__file__).parents[1] / "vsd_fleet_ms/fuel_requests.py")
        self.service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.service)

    def tearDown(self):
        self.modules.stop()

    @staticmethod
    def fail_with(message, exc):
        raise exc(message)

    def get_value(self, dt, name, fields, **kwargs):
        if dt == "Truck":
            return None
        record = self.records.get((dt, name), Record())
        if isinstance(fields, list):
            return Record({field: record.get(field) for field in fields})
        return record.get(fields)

    def get_values(self, dt, filters, fields, **kwargs):
        candidates = [self.request] if dt == "Fuel Requests" else self.trip.fuel_request_history
        return [Record({field: record.get(field) for field in ([fields] if isinstance(fields, str) else fields)})
                for record in candidates if all(record.get(key) == value for key, value in filters.items())]

    def set_value(self, dt, name, field, value=None):
        self.records[(dt, name)].update(field if isinstance(field, dict) else {field: value})

    def new_doc(self, dt):
        doc = Record(doctype=dt, company="Parent", currency="ZMW", items=[], docstatus=0)
        def append(field, values):
            row = Record(values)
            doc[field].append(row)
            return row
        def insert():
            doc.name = "PO-1"
            self.records[(dt, doc.name)] = doc
            self.created.append(doc)
            return doc
        doc.append, doc.insert = append, insert
        return doc

    def repair(self):
        return self.service.repair_pending_request(self.request.name, self.trip.name,
            self.row.name, "Parent", "ZMW", "TZS", 800, 3000)

    def bad_defaults(self):
        self.request.company = "Parent"
        self.row.currency = "ZMW"

    def test_new_row_overrides_user_currency_with_trip_currency(self):
        self.row["__islocal"] = 1
        self.row.currency = "ZMW"
        self.service.prepare_rows(self.trip)
        self.assertEqual(self.row.currency, "TZS")
        self.assertEqual(self.row.total_cost, 2400000)

    def test_saved_foreign_price_not_silently_converted(self):
        self.row.currency = "ZMW"
        self.service.prepare_rows(self.trip)
        self.assertEqual(self.row.currency, "ZMW")

    def test_new_header_uses_trip_company(self):
        self.request["__islocal"] = 1
        self.request.company = "Parent"
        self.service.validate_request(self.request)
        self.assertEqual(self.request.company, "Company-TZ")

    def test_existing_mismatched_header_blocks_approval_and_po(self):
        self.request.company = "Parent"
        with self.assertRaises(ValueError): self.service.decide(self.row.name, "Approved")
        self.row.status = "Approved"
        with self.assertRaises(ValueError): self.service.create_purchase_order(self.trip.name, self.row.name)
        self.assertEqual(self.created, [])

    def test_wrong_currency_blocks_approval(self):
        self.row.currency = "ZMW"
        with self.assertRaises(ValueError): self.service.decide(self.row.name, "Approved")
        self.assertEqual(self.row.status, "Requested")

    def test_pending_correction_changes_only_metadata_and_keeps_rate(self):
        self.bad_defaults()
        result = self.repair()
        self.assertEqual(self.request.company, "Company-TZ")
        self.assertEqual(self.row.currency, "TZS")
        self.assertEqual(self.row.cost_per_litre, 3000)
        self.assertEqual(self.row.total_cost, 2400000)
        self.assertFalse(result["ledger_changed"])
        self.assertEqual(self.created, [])
        self.trip.add_comment.assert_called_once()

    def test_correction_refuses_processed_or_changed_inputs(self):
        for field, value in [("status", "Approved"), ("purchase_order", "PO-X"),
                             ("receipt_date", "2026-12-01"), ("quantity", 900),
                             ("cost_per_litre", 3500), ("approved_by", "Someone")]:
            with self.subTest(field=field):
                self.bad_defaults()
                old = self.row.get(field)
                self.row[field] = value
                with self.assertRaises(ValueError): self.repair()
                self.assertEqual(self.request.company, "Parent")
                self.assertEqual(self.row.currency, "ZMW")
                self.row[field] = old

    def test_correction_refuses_multirow_header(self):
        self.bad_defaults()
        self.trip.fuel_request_history.append(Record(self.row, name="FUEL-2"))
        with self.assertRaises(ValueError): self.repair()
        self.assertEqual(self.row.currency, "ZMW")

    def test_guest_and_denied_trip_permission_block_writes(self):
        self.frappe.session.user = "Guest"
        with self.assertRaises(PermissionError): self.service.decide(self.row.name, "Approved")
        self.frappe.session.user = "Administrator"
        object.__setattr__(self.trip, "check_permission", Mock(side_effect=PermissionError))
        with self.assertRaises(PermissionError): self.service.decide(self.row.name, "Approved")
        self.assertEqual(self.row.status, "Requested")

    def test_approval_uses_authenticated_actor_and_updates_header(self):
        self.service.decide(self.row.name, "Approved")
        self.assertEqual(self.row.approved_by, "Administrator")
        self.assertEqual(self.request.status, "Fully Processed")
        self.assertEqual(self.service.decide(self.row.name, "Approved"), "Request Updated")

    def test_duplicate_disbursement_is_one_draft_purchase_order(self):
        self.row.status = "Approved"
        name = self.service.create_purchase_order(self.trip.name, self.row.name)
        self.assertEqual(self.service.create_purchase_order(self.trip.name, self.row.name), name)
        self.assertEqual(len(self.created), 1)
        po = self.created[0]
        self.assertEqual((po.company, po.currency, po.supplier, po.docstatus),
            ("Company-TZ", "TZS", "Supplier-TZ", 0))
        self.assertEqual((po["items"][0].qty, po["items"][0].rate), (800, 3000))
        self.assertIsNone(po.department)

    def test_stock_item_requires_truck_warehouse_but_nonstock_does_not(self):
        self.row.status = "Approved"
        self.item.is_stock_item = 1
        with self.assertRaises(ValueError): self.service.create_purchase_order(self.trip.name, self.row.name)
        self.assertEqual(self.created, [])

    def test_linked_purchase_from_another_company_is_not_reused(self):
        self.row.status = "Approved"
        name = self.service.create_purchase_order(self.trip.name, self.row.name)
        self.records[("Purchase Order", name)].company = "Other Company"
        with self.assertRaises(ValueError):
            self.service.create_purchase_order(self.trip.name, self.row.name)
        self.assertEqual(len(self.created), 1)

    def test_failed_native_purchase_insert_leaves_row_unlinked(self):
        self.row.status = "Approved"
        original_new_doc = self.frappe.new_doc
        def new_doc(dt):
            doc = original_new_doc(dt)
            doc.insert = Mock(side_effect=ValueError("Native PO validation failed"))
            return doc
        self.frappe.new_doc = new_doc
        with self.assertRaises(ValueError):
            self.service.create_purchase_order(self.trip.name, self.row.name)
        self.assertIsNone(self.row.purchase_order)
        self.assertEqual(self.created, [])

    def test_other_trip_or_child_table_cannot_be_used_for_purchase(self):
        self.row.status = "Approved"
        with self.assertRaises(ValueError): self.service.create_purchase_order("TRIP-other", self.row.name)
        self.row.parentfield = "another_table"
        with self.assertRaises(ValueError): self.service.create_purchase_order(self.trip.name, self.row.name)

    def test_nonpositive_amounts_block_processing(self):
        for field in ("quantity", "cost_per_litre"):
            with self.subTest(field=field):
                old = self.row[field]
                self.row[field] = 0
                with self.assertRaises(ValueError): self.service.decide(self.row.name, "Approved")
                self.row[field] = old


if __name__ == "__main__":
    unittest.main()
