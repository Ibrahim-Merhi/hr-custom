import frappe
from frappe import _


def execute():
    original = "Maternity Leave"
    days = "Maternity Leave - Days"
    hours = "Maternity Leave - Hours"
    if frappe.db.exists("Leave Type", original):
        if frappe.db.exists("Leave Type", days):
            frappe.throw(_("Both maternity leave types exist. Review them before renaming."))
        if frappe.db.get_value("Leave Type", original, "custom_leave_unit") != "Days":
            frappe.throw(_("The existing Maternity Leave must be measured in days."))
        frappe.rename_doc("Leave Type", original, days, ignore_permissions=True)
        frappe.db.set_value("Leave Type", days, "leave_type_name", days)
    if not frappe.db.exists("Leave Type", days):
        return
    if frappe.db.exists("Leave Type", hours):
        return
    hourly = frappe.copy_doc(frappe.get_doc("Leave Type", days))
    hourly.leave_type_name = hours
    hourly.custom_leave_unit = "Hours"
    hourly.custom_legacy_leave_type_code = None
    hourly.allow_over_allocation = 1
    hourly.insert(ignore_permissions=True)
