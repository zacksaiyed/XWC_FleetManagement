"""Isolated mapper tests; native currency/ledger validation needs a Bench site."""
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class Record(dict):
    def __getattribute__(self, key):
        if key == 'items' and key in self:
            return self[key]
        return super().__getattribute__(key)

    def __getattr__(self, key):
        return self.get(key)

    def __setattr__(self, key, value):
        self[key] = value


class CargoBillingTests(unittest.TestCase):
    def setUp(self):
        self.row = Record(name='Cargo-1', service_item='Transportation Service', rate=2080,
            currency='USD', net_weight=26000, transporter_type='In House', assigned_truck='T845FHZ',
            created_trip='TRIP-0001', cargo_route='Ndola - Dar es Salaam')
        self.source = Record(name='CRG-1', docstatus=0, company='Tanzania', customer='ETG', cargo_details=[self.row])
        self.source.check_permission, self.source.save = Mock(), Mock()
        self.item = Record(stock_uom='Nos', is_sales_item=1, is_stock_item=0, disabled=0)
        self.invoice = Record(doctype='Sales Invoice', docstatus=0, items=[])
        self.invoice.set_taxes, self.invoice.set_missing_values = Mock(), Mock()
        self.invoice.calculate_taxes_and_totals = Mock()
        self.invoice.insert = Mock(side_effect=lambda: self.invoice.update(name='SINV-1'))
        self.invoice.check_permission = Mock()
        def append(field, data):
            row = Record(data)
            self.invoice[field].append(row)
            return row
        self.invoice.append = append
        self.frappe = types.ModuleType('frappe')
        self.frappe._ = lambda text: text
        self.frappe.session = Record(user='Administrator')
        self.frappe.PermissionError = PermissionError
        self.frappe.throw = lambda msg, exc=ValueError: (_ for _ in ()).throw(exc(msg))
        self.frappe.get_doc = Mock(side_effect=lambda dt, name, **kw: {
            'Cargo Registration': self.source, 'Item': self.item, 'Sales Invoice': self.invoice}[dt])
        self.frappe.db = Mock()
        self.frappe.db.get_value.return_value = 0
        self.frappe.new_doc = Mock(return_value=self.invoice)
        self.frappe.msgprint = Mock()
        utils = types.ModuleType('frappe.utils')
        utils.cint = lambda v: int(v or 0)
        utils.flt = lambda v: float(v or 0)
        utils.nowdate = lambda: '2026-12-01'
        dims = types.ModuleType('vsd_fleet_ms.utils.dimension')
        dims.set_dimension = Mock()
        self.patcher = patch.dict(sys.modules, {'frappe': self.frappe, 'frappe.utils': utils,
            'vsd_fleet_ms.utils.dimension': dims})
        self.patcher.start()
        spec = importlib.util.spec_from_file_location('cargo_under_test', Path(__file__).parents[1] / 'vsd_fleet_ms/cargo_billing.py')
        self.service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.service)

    def tearDown(self):
        self.patcher.stop()

    def create(self, names=None):
        return self.service.create_invoice(json.dumps({'name':'CRG-1', 'company':'Forged'}),
            json.dumps(names if names is not None else [{'name':'Cargo-1', 'rate':1, 'currency':'ZMW'}]))

    def test_missing_optional_fields_uses_one_load_and_service_uom(self):
        self.create()
        line = self.invoice.items[0]
        self.assertEqual((line.qty, line.uom, line.rate), (1, 'Nos', 2080))
        self.assertEqual(line.qty * line.rate, 2080)
        self.assertEqual((self.invoice.company, self.invoice.customer, self.invoice.currency), ('Tanzania', 'ETG', 'USD'))
        self.assertEqual(self.row.invoice, 'SINV-1')
        self.invoice.insert.assert_called_once_with()
        self.source.check_permission.assert_called_with('write')
        self.frappe.get_doc.assert_any_call('Cargo Registration', 'CRG-1', for_update=True)
        self.assertEqual(self.invoice.docstatus, 0)

    def test_retry_reuses_linked_invoice(self):
        first = self.create()
        self.assertIs(self.create(), first)
        self.invoice.insert.assert_called_once()
        self.invoice.check_permission.assert_called_with('read')

    def test_foreign_row_rejected(self):
        with self.assertRaises(ValueError): self.create([{'name':'Other'}])
        self.invoice.insert.assert_not_called()

    def test_duplicate_selection_rejected(self):
        with self.assertRaises(ValueError): self.create([{'name':'Cargo-1'}] * 2)

    def test_empty_selection_rejected(self):
        with self.assertRaises(ValueError): self.create([])

    def test_mixed_currency_rejected(self):
        self.source.cargo_details.append(Record(self.row, name='Cargo-2', currency='TZS'))
        with self.assertRaises(ValueError): self.create([{'name':'Cargo-1'}, {'name':'Cargo-2'}])

    def test_cancelled_source_rejected(self):
        self.source.docstatus = 2
        with self.assertRaises(ValueError): self.create()

    def test_guest_rejected(self):
        self.frappe.session.user = 'Guest'
        with self.assertRaises(PermissionError): self.create()

    def test_write_permission_not_bypassed(self):
        self.source.check_permission.side_effect = PermissionError('denied')
        with self.assertRaises(PermissionError): self.create()
        self.invoice.insert.assert_not_called()

    def test_failed_native_insert_does_not_link_source(self):
        self.invoice.insert.side_effect = PermissionError('denied')
        with self.assertRaises(PermissionError): self.create()
        self.assertFalse(self.row.invoice)
        self.source.save.assert_not_called()

    def test_cancelled_link_requires_review(self):
        self.create()
        self.invoice.docstatus = 2
        with self.assertRaises(ValueError): self.create()
        self.invoice.insert.assert_called_once()

    def test_nonpositive_rate_rejected(self):
        self.row.rate = 0
        with self.assertRaises(ValueError): self.create()

    def test_stock_item_rejected(self):
        self.item.is_stock_item = 1
        with self.assertRaises(ValueError): self.create()

    def test_legacy_tonne_billing_converts_saved_kg(self):
        self.row.update(allow_bill_on_weight=1, bill_uom='Tonne')
        self.assertEqual(self.service.billing_item(self.row)['qty'], 26)

    def test_legacy_kg_billing_uses_saved_kg(self):
        self.row.update(allow_bill_on_weight=1, bill_uom='Kg')
        self.assertEqual(self.service.billing_item(self.row)['qty'], 26000)

    def test_weight_billing_without_unit_rejected(self):
        self.row.allow_bill_on_weight = 1
        with self.assertRaises(ValueError): self.service.billing_item(self.row)

    def test_description_escapes_saved_text(self):
        self.row.cargo_route = '<script>'
        self.assertIn('&lt;script&gt;', self.service.billing_item(self.row)['description'])


if __name__ == '__main__':
    unittest.main()
