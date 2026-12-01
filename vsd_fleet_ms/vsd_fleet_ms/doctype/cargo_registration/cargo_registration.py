# Copyright (c) 2023, VV SYSTEMS DEVELOPER LTD and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
import frappe
from frappe.model.document import Document
from vsd_fleet_ms.vsd_fleet_ms.doctype.requested_payment.requested_payment import request_funds

class CargoRegistration(Document):
    def before_save(self):
        if self.get('requested_fund'):
            for row in self.get('requested_fund'):
                if row.request_status == "Requested":
                    funds_args = {
                        "reference_doctype": 'Cargo Registration',
                        "reference_docname": self.name,
                        "company": self.company
                    }
                    request_funds(**funds_args)
                    break 


@frappe.whitelist()
def create_sales_invoice(doc, rows):
    from vsd_fleet_ms.cargo_billing import create_invoice

    return create_invoice(doc, rows)
