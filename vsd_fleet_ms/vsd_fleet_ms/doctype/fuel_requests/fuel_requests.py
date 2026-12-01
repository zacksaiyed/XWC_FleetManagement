# Copyright (c) 2023, VV SYSTEMS DEVELOPER LTD and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
import json
import frappe
import time
import datetime
from frappe.model.document import Document
from frappe import _, msgprint
from frappe.model.mapper import get_mapped_doc
from frappe.utils import nowdate

class FuelRequests(Document):
    def validate(self):
        from vsd_fleet_ms.fuel_requests import validate_request
        validate_request(self)

    def onload(self):
        trip = frappe.get_doc(self.reference_doctype, self.reference_docname)
        if not self.main_route:
            self.set("main_route", trip.route)
        if not self.truck:
            self.set("truck", trip.truck_number)
        if not self.truck_driver:
            self.set("truck_driver", trip.assigned_driver)
        if not self.driver_name:
            self.set("driver_name", trip.driver_name)

    def get_all_children(self, parenttype=None):
        # For getting children
        return []

    def update_children(self):
        """update child tables"""

    def before_save(self):
        for row in self.approved_requests:
            doc = frappe.get_doc("Fuel Requests Table", row.name)
            doc.db_set("disbursement_type", row.disbursement_type)
            doc.db_set("supplier", row.supplier)
            doc.db_set("receipt_date", row.receipt_date)
            doc.db_set("receipt_time", row.receipt_time)
            doc.db_set("received_by", row.received_by)

    def load_from_db(self):
        """Load document and children from database and create properties
        from fields"""
        if not getattr(self, "_metaclass", False) and self.meta.issingle:
            single_doc = frappe.db.get_singles_dict(self.doctype)
            if not single_doc:
                single_doc = frappe.new_doc(self.doctype).as_dict()
                single_doc["name"] = self.doctype
                del single_doc["__islocal"]

            super(Document, self).__init__(single_doc)
            self.init_valid_columns()
            self._fix_numeric_types()

        else:
            d = frappe.db.get_value(self.doctype, self.name, "*", as_dict=1)
            if not d:
                frappe.throw(
                    _("{0} {1} not found").format(_(self.doctype), self.name),
                    frappe.DoesNotExistError,
                )

            super(Document, self).__init__(d)

        if self.name == "DocType" and self.doctype == "DocType":
            from frappe.model.meta import doctype_table_fields

            table_fields = doctype_table_fields
        else:
            table_fields = self.meta.get_table_fields()

        for df in table_fields:
            if df.fieldname == "approved_requests":
                # Load approved or rejected requests
                children_main_approved = frappe.db.get_values(
                    df.options,
                    {
                        "parent": self.get("reference_docname"),
                        "parenttype": self.get("reference_doctype"),
                        "parentfield": "fuel_request_history",
                        "status": "Approved",
                    },
                    "*",
                    as_dict=True,
                    order_by="idx asc",
                )
                children_main_rejected = frappe.db.get_values(
                    df.options,
                    {
                        "parent": self.get("reference_docname"),
                        "parenttype": self.get("reference_doctype"),
                        "parentfield": "fuel_request_history",
                        "status": "Rejected",
                    },
                    "*",
                    as_dict=True,
                    order_by="idx asc",
                )
                children_return_approved = frappe.db.get_values(
                    df.options,
                    {
                        "parent": self.get("reference_docname"),
                        "parenttype": self.get("reference_doctype"),
                        "parentfield": "return_fuel_request",
                        "status": "Approved",
                    },
                    "*",
                    as_dict=True,
                    order_by="idx asc",
                )
                children_return_rejected = frappe.db.get_values(
                    df.options,
                    {
                        "parent": self.get("reference_docname"),
                        "parenttype": self.get("reference_doctype"),
                        "parentfield": "return_fuel_request",
                        "status": "Rejected",
                    },
                    "*",
                    as_dict=True,
                    order_by="idx asc",
                )
                children = (
                    children_main_approved
                    + children_main_rejected
                    + children_return_approved
                    + children_return_rejected
                )
                if children:
                    self.set(df.fieldname, children)
                else:
                    self.set(df.fieldname, [])
            elif df.fieldname == "requested_fuel":
                # Load requests which are not approved nor rejected
                children_main_requested = frappe.db.get_values(
                    df.options,
                    {
                        "parent": self.get("reference_docname"),
                        "parenttype": self.get("reference_doctype"),
                        "parentfield": "fuel_request_history",
                        "status": "Requested",
                    },
                    "*",
                    as_dict=True,
                    order_by="idx asc",
                )
                children_return_requested = frappe.db.get_values(
                    df.options,
                    {
                        "parent": self.get("reference_docname"),
                        "parenttype": self.get("reference_doctype"),
                        "parentfield": "return_fuel_request",
                        "status": "Requested",
                    },
                    "*",
                    as_dict=True,
                    order_by="idx asc",
                )
                children = children_main_requested + children_return_requested
                if children:
                    self.set(df.fieldname, children)
                else:
                    self.set(df.fieldname, [])

        # sometimes __setup__ can depend on child values, hence calling again at the end
        if hasattr(self, "__setup__"):
            self.__setup__()

@frappe.whitelist()
def set_status(doc):
    from vsd_fleet_ms.fuel_requests import source_context, sync_status, validate_row
    trip, row, request = source_context(doc)
    validate_row(trip, row, request)
    sync_status(trip, request)


@frappe.whitelist()
def approve_request(request_docname, **args):
    from vsd_fleet_ms.fuel_requests import decide
    return decide(request_docname, "Approved")


@frappe.whitelist()
def reject_request(request_docname, **args):
    from vsd_fleet_ms.fuel_requests import decide
    return decide(request_docname, "Rejected")


@frappe.whitelist()
def make_stock_entry(source_name, target_doc=None):
    doc = get_mapped_doc(
        "Fuel Requests",
        source_name,
        {
            "Fuel Requests": {
                "doctype": "Stock Entry",
                "field_map": {},
                "validation": {
                    "docstatus": ["=", 0],
                },
            },
            "Fuel Requests Table": {
                "doctype": "Stock Entry Detail",
                "field_map": {
                    "name": "fuel_request_table",
                    "parent": "fuel_request",
                    # "total_cost": "basic_amount",
                    "quantity": "qty",
                    source_name: "fuel_request",
                    # "cost_per_litre": "basic_rate",
                },
            },
        },
        target_doc,
    )
    return doc

