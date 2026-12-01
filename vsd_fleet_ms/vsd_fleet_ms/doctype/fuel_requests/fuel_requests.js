// Copyright (c) 2023, VV SYSTEMS DEVELOPER LTD and contributors
// For license information, please see license.txt

frappe.ui.form.on('Fuel Requests', {
    onload: function (frm) {
        //Load the approve and reject buttons
        var html = '<button style="background-color: green; color: #FFF;" class="btn btn-default btn-xs" onclick="cur_frm.cscript.approve_request(\'' + frm + '\');">Approve</button> ';
        html += '<button style="background-color: red; color: #FFF;" class="btn btn-default btn-xs" onclick="cur_frm.cscript.reject_request(\'' + frm + '\');">Reject</button>';
        $(frm.fields_dict.approve_buttons.wrapper).html(html);

    },

    refresh: function (frm, cdt, cdn) {
        if (frm.doc.requested_fuel.length > 0 && frm.doc.approved_requests.length < 1 && frm.doc.status != "Waiting Approval"){
            frappe.db.set_value(frm.doc.doctype,frm.doc.name,"status","Waiting Approval")
        }
        if (frm.doc.requested_fuel.length > 0 && frm.doc.approved_requests.length > 0 && frm.doc.status != "Partially Processed"){
            frappe.db.set_value(frm.doc.doctype,frm.doc.name,"status","Partially Processed")
        }
        if (frm.doc.requested_fuel.length < 1 && frm.doc.approved_requests.length > 0 && frm.doc.status != "Fully Processed"){
            frappe.db.set_value(frm.doc.doctype,frm.doc.name,"status","Fully Processed")
        }
        frm.events.show_hide_sections(frm);

        // Hide delete buttons for Requested fuel Child Doctype
        $('*[data-fieldname="requested_fuel"]').find('.grid-remove-rows').hide();
        $('*[data-fieldname="requested_fuel"]').find('.grid-remove-all-rows').hide();
        $('*[data-fieldname="requested_fuel"]').find('.grid-add-row').hide();
        $('*[data-fieldname="approved_requests"]').find('.btn[data-fieldname="create_purchase_order"]').hide();

        // if (cur_frm.doc.status === "Fully Processed") {
        //     frappe.msgprint(locals[cdt][cdn].status);
        //     var row = frm.fields_dict['approved_requests'].grid.grid_rows_by_docname[cdn];

        //     if (row.doc.status == "Approved") {

        //         cur_frm.add_custom_button(__('Purchase Order'), function () {
        //             frm.events.make_purchase_order(frm);
        //         }, __("Make"));
        //         cur_frm.add_custom_button(__('Issue Fuel'), function () {
        //             frm.events.make_stock_entry(frm);
        //         }, __("Make"));
        //     }
        // }
    },

    show_hide_sections: function (frm) {
        frm.toggle_display(['approve_buttons', 'section_requested_fuel'], (frm.doc.requested_fuel.length > 0));
    },

    show_hide_request_fields: function (frm, cdt, cdn) {
        var row = frm.fields_dict['approved_requests'].grid.grid_rows_by_docname[cdn];
        if (row.doc.status == "Approved") {
            row.toggle_editable('disburcement_type', (row.doc.receipt_date == null));
            row.toggle_editable('supplier', (row.doc.receipt_date == null && row.doc.disburcement_type == "From Supplier"));
            row.toggle_editable('receipt_date', ((row.doc.disburcement_type == "From Supplier" && row.doc.supplier) || (row.doc.disburcement_type == "Cash")));
            row.toggle_editable('receipt_time', ((row.doc.disburcement_type == "From Supplier" && row.doc.supplier) || (row.doc.disburcement_type == "Cash")));
        }
    },
    make_purchase_order: function (frm) {
        frappe.model.open_mapped_doc({
            method: "vsd_fleet_ms.vsd_fleet_ms.doctype.fuel_requests.fuel_requests.make_purchase_order",
            frm: cur_frm
        });
    },
    make_stock_entry: function (frm) {
        frappe.model.open_mapped_doc({
            method: "vsd_fleet_ms.vsd_fleet_ms.doctype.fuel_requests.fuel_requests.make_stock_entry",
            frm: cur_frm
        });
    },
});


frappe.ui.form.on('Fuel Requests Table', {
    
    form_render(frm, cdt, cdn) {
        frm.fields_dict.approved_requests.grid.wrapper.find('.btn[data-fieldname="create_purchase_order"]').hide();
        frm.fields_dict.requested_fuel.grid.wrapper.find('.grid-delete-row').hide();
        frm.fields_dict.requested_fuel.grid.wrapper.find('.grid-duplicate-row').hide();
        frm.fields_dict.requested_fuel.grid.wrapper.find('.grid-move-row').hide();
        frm.fields_dict.requested_fuel.grid.wrapper.find('.grid-append-row').hide();
        frm.fields_dict.requested_fuel.grid.wrapper.find('.grid-insert-row-below').hide();
        frm.fields_dict.requested_fuel.grid.wrapper.find('.grid-insert-row').hide();
        
    }
});


// Wait for each server decision and its status update before reloading.
function process_selected_fuel_requests(action) {
    const frm = cur_frm;
    const selected = frm.get_selected().requested_fuel || [];
    if (!selected.length) {
        frappe.msgprint(__("Please select requests to process."));
        return;
    }
    frappe.confirm(__("Confirm: {0} selected fuel requests?", [action]), async () => {
        for (const name of selected) {
            await frappe.call({
                method: `vsd_fleet_ms.vsd_fleet_ms.doctype.fuel_requests.fuel_requests.${action}_request`,
                freeze: true,
                args: { request_docname: name }
            });
        }
        await frm.reload_doc();
    });
}

cur_frm.cscript.approve_request = () => process_selected_fuel_requests("approve");
cur_frm.cscript.reject_request = () => process_selected_fuel_requests("reject");
