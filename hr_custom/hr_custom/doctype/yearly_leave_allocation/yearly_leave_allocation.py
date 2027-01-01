import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate

from hr_custom.services.yearly_leave_allocation import (
    cancel_generated_allocations,
    enqueue_generation,
    get_allowed_companies,
    validate_master,
)


class YearlyLeaveAllocation(Document):
    def validate(self):
        validate_master(self, strict=self.docstatus == 1)

    def before_submit(self):
        if not {"HR Manager", "System Manager"}.intersection(frappe.get_roles()):
            frappe.throw(_("Only an HR Manager can submit yearly leave allocations."), frappe.PermissionError)
        validate_master(self, strict=True)
        self.status = "Processing"

    def on_submit(self):
        enqueue_generation(self.name)

    def on_update_after_submit(self):
        previous = self.get_doc_before_save()
        employees = {row.name: row.employee for row in self.employees}
        if any(employees.get(row.name) != row.employee for row in previous.employees):
            frappe.throw(_("Keep employee rows and use Exclude only for employees who receive no leave."))
        if len({row.employee for row in self.employees}) != len(self.employees):
            frappe.throw(_("Each employee must appear only once."))
        if self.get_doc_before_save().status == "Processing":
            frappe.throw(_("Wait until allocation processing finishes."))
        if not {"HR Manager", "System Manager"}.intersection(frappe.get_roles()):
            frappe.throw(_("Only an HR Manager can change submitted leave allocations."), frappe.PermissionError)
        validate_master(self, strict=True)
        current = {row.name: row for row in self.allocations}
        for old in previous.allocations:
            if old.name not in current:
                self.remove_allowance(old)
            elif current[old.name].employee != old.employee:
                frappe.throw(_("An existing allowance cannot be transferred to another employee."))
        frappe.db.set_value(self.doctype, self.name, "status", "Processing", update_modified=False)
        enqueue_generation(self.name)

    def remove_allowance(self, row):
        if not row.standard_leave_allocation:
            return
        allocation = frappe.get_doc("Leave Allocation", row.standard_leave_allocation)
        if allocation.docstatus == 2:
            return
        if (allocation.get("custom_yearly_leave_allocation") != self.name
                or allocation.get("custom_yearly_leave_allocation_detail") != row.name
                or allocation.employee != row.employee or allocation.leave_type != row.leave_type):
            frappe.throw(_("Review the separately linked allocation {0} before removing this row.").format(allocation.name))
        if allocation.docstatus == 0:
            allocation.delete()
            return
        if frappe.db.exists("Leave Application", {
            "employee": row.employee, "leave_type": row.leave_type, "docstatus": 1,
            "status": "Approved", "from_date": ["<=", allocation.to_date],
            "to_date": [">=", allocation.from_date],
        }):
            frappe.throw(_("Allocation {0} has approved leave. Review those requests before removing it.").format(allocation.name))
        allocation.cancel()

    def before_cancel(self):
        if self.status == "Processing":
            frappe.throw(_("Please wait until allocation processing is complete before cancelling."))
        cancel_generated_allocations(self)
        self.status = "Cancelled"


@frappe.whitelist()
def employee_allocation_status(name):
    doc = frappe.get_doc("Yearly Leave Allocation", name)
    doc.check_permission("read")
    links = [row.standard_leave_allocation for row in doc.allocations if row.standard_leave_allocation]
    allocations = {a.name: a for a in frappe.get_all("Leave Allocation",
        filters={"name": ["in", links or [""]], "docstatus": 1},
        fields=["name", "employee", "leave_type", "from_date", "to_date", "new_leaves_allocated",
                "custom_yearly_leave_allocation"])}
    result = {}
    for emp in doc.employees:
        rows = [row for row in doc.allocations if row.employee == emp.employee and flt(row.allocated_amount) > 0]
        count = 0
        for row in rows:
            allocation = allocations.get(row.standard_leave_allocation)
            if (allocation and allocation.employee == row.employee and allocation.leave_type == row.leave_type
                    and allocation.from_date == getdate(row.from_date) and allocation.to_date == getdate(row.to_date)
                    and getdate(doc.from_date) <= allocation.from_date <= allocation.to_date <= getdate(doc.to_date)
                    and allocation.custom_yearly_leave_allocation in (None, "", doc.name)
                    and flt(allocation.new_leaves_allocated, 2) == flt(row.allocated_amount, 2)):
                count += 1
        if any(row.allocation_status == "Failed" for row in doc.allocations if row.employee == emp.employee):
            label, color = "Failed", "red"
        elif emp.exclude_from_allocation:
            label, color = "Excluded", "gray"
        elif not rows:
            label, color = "No allowance", "gray"
        elif count == len(rows):
            label, color = "Created", "green"
        elif doc.status == "Processing":
            label, color = "Processing", "blue"
        else:
            label, color = "Needs update", "orange"
        result[emp.employee] = dict(label=label, color=color, count=count, total=len(rows))
    return result


@frappe.whitelist()
def new_employees(name):
    doc = frappe.get_doc("Yearly Leave Allocation", name)
    doc.check_permission("write")
    if doc.docstatus != 1 or doc.status == "Processing" or not {"HR Manager", "System Manager"}.intersection(frappe.get_roles()):
        frappe.throw(_("This allocation is unavailable for changes."), frappe.PermissionError)
    return _eligible_employees(doc)


def _eligible_employees(doc):
    filters = {"company": ["in", get_allowed_companies(doc)], "status": "Active"}
    if frappe.get_meta("Employee").has_field("custom_is_payroll_identity"):
        filters["custom_is_payroll_identity"] = 0
    for field in ("branch", "department", "employment_type", "designation"):
        value = doc.get(f"filter_{field}")
        if value:
            filters[field] = value
    existing = {row.employee for row in doc.employees + doc.allocations}
    rows = frappe.get_list("Employee", filters=filters, fields=["name", "employee_name", "attendance_device_id", "department", "branch", "designation", "employment_type", "status", "date_of_joining"], order_by="employee_name asc", limit_page_length=0)
    return [row for row in rows if row.name not in existing and getdate(row.date_of_joining) <= getdate(doc.to_date)]


@frappe.whitelist(methods=["POST"])
def generate_employees(name):
    doc = frappe.get_doc("Yearly Leave Allocation", name)
    doc.check_permission("write")
    if doc.docstatus:
        frappe.throw(_("Employees can only be generated in Draft."))
    rows = _eligible_employees(doc)
    for row in rows:
        doc.append("employees", {"employee": row.name, "employee_status": row.status, "is_active": 1})
    doc.save()
    return {"added": len(rows), "total": len(doc.employees)}


@frappe.whitelist(methods=["POST"])
def add_employees(name, employees):
    frappe.db.sql("select name from `tabYearly Leave Allocation` where name=%s for update", name)
    selected = set(frappe.parse_json(employees))
    rows = [row for row in new_employees(name) if row.name in selected]
    if not selected or len(rows) != len(selected):
        frappe.throw(_("Refresh the employee list and select eligible employees."))
    doc = frappe.get_doc("Yearly Leave Allocation", name)
    append_new_employees(doc, rows)
    doc.save()
    return {"added": len(rows)}


def append_new_employees(doc, rows):
    types = {row.leave_type: row.leave_unit for row in doc.allocations}
    for row in rows:
        doc.append("employees", {"employee": row.name, "employee_name": row.employee_name, "attendance_device_id": row.attendance_device_id, "department": row.department, "branch": row.branch, "designation": row.designation, "employment_type": row.employment_type, "employee_status": row.status, "is_active": 1})
        for kind, unit in sorted(types.items()):
            doc.append("allocations", {"employee": row.name, "employee_name": row.employee_name,
                "leave_type": kind, "leave_unit": unit, "allocated_amount": 0,
                "from_date": max(getdate(doc.from_date), getdate(row.date_of_joining)),
                "to_date": doc.to_date, "allocation_status": "Pending"})


@frappe.whitelist(methods=["POST"])
def duplicate_next_year(name):
    source = frappe.get_doc("Yearly Leave Allocation", name)
    source.check_permission("read")
    if source.docstatus != 1 or source.status == "Processing":
        frappe.throw(_("Select a submitted allocation after processing finishes."))
    year = cint(source.allocation_year) + 1
    if frappe.db.exists(source.doctype, {"company": source.company, "allocation_year": year, "docstatus": ["<", 2]}):
        frappe.throw(_("An allocation already exists for this company and year."))
    doc = frappe.get_doc({"doctype": source.doctype, "company": source.company, "allocation_year": year,
                          "from_date": f"{year}-01-01", "to_date": f"{year}-12-31"})
    for row in source.companies:
        doc.append("companies", {"company": row.company})
    for field in ("branch", "department", "employment_type", "designation"):
        doc.set(f"filter_{field}", source.get(f"filter_{field}"))
    eligible = {row.name: row for row in _eligible_employees(doc)}
    for row in source.employees:
        if row.employee in eligible:
            employee = eligible[row.employee]
            doc.append("employees", {"employee": row.employee, "exclude_from_allocation": row.exclude_from_allocation,
                                    "employee_name": employee.employee_name, "attendance_device_id": employee.attendance_device_id})
    active = {row.employee for row in doc.employees}
    for row in source.allocations:
        if row.employee in active:
            doc.append("allocations", {"employee": row.employee, "leave_type": row.leave_type,
                "allocated_amount": row.allocated_amount, "from_date": doc.from_date,
                "to_date": doc.to_date, "allocation_status": "Pending"})
    append_new_employees(doc, [employee for key, employee in eligible.items() if key not in active])
    doc.insert()
    return doc.name


@frappe.whitelist(methods=["POST"])
def generate_allowances(name):
    doc = frappe.get_doc("Yearly Leave Allocation", name)
    doc.check_permission("write")
    if doc.docstatus:
        frappe.throw(_("Allowances can only be generated in Draft."))
    leave_types = frappe.get_all("Leave Type", filters={"is_lwp": 0}, fields=["name", "custom_leave_unit"], order_by="name")
    existing = {(row.employee, row.leave_type, str(row.from_date), str(row.to_date)) for row in doc.allocations}
    added = 0
    active_employees = set(frappe.get_all("Employee", filters={"name": ["in", [row.employee for row in doc.employees] or [""]], "status": "Active"}, pluck="name"))
    for employee in (row.employee for row in doc.employees if not row.exclude_from_allocation and row.employee in active_employees):
        for leave_type in leave_types:
            key = (employee, leave_type.name, str(doc.from_date), str(doc.to_date))
            if key in existing:
                continue
            doc.append("allocations", {"employee": employee, "employee_name": frappe.db.get_value("Employee", employee, "employee_name"), "leave_type": leave_type.name, "leave_unit": leave_type.custom_leave_unit or "Days", "allocated_amount": 0, "from_date": doc.from_date, "to_date": doc.to_date, "allocation_status": "Pending"})
            existing.add(key)
            added += 1
    doc.save()
    return {"added": added, "total": len(doc.allocations)}


@frappe.whitelist(methods=["POST"])
def copy_previous_year(name):
    doc = frappe.get_doc("Yearly Leave Allocation", name)
    doc.check_permission("write")
    if doc.docstatus or doc.allocations:
        frappe.throw(_("Copy Previous Year requires a Draft with no allowance rows."))
    previous = frappe.db.get_value("Yearly Leave Allocation", {"company": doc.company, "allocation_year": cint(doc.allocation_year) - 1, "docstatus": ["<", 2]}, "name", order_by="modified desc")
    if not previous:
        frappe.throw(_("No previous-year allocation was found for this company."))
    source = frappe.get_doc("Yearly Leave Allocation", previous)
    existing_companies = {row.company for row in doc.companies}
    for company_row in source.companies:
        if company_row.company != doc.company and company_row.company not in existing_companies:
            doc.append("companies", {"company": company_row.company})
            existing_companies.add(company_row.company)
    active_employees = set(frappe.get_all("Employee", filters={"name": ["in", [row.employee for row in source.employees] or [""]], "status": "Active"}, pluck="name"))
    for row in source.employees:
        if row.employee not in active_employees:
            continue
        doc.append("employees", {key: row.get(key) for key in ("employee", "employee_name", "attendance_device_id", "department", "branch", "designation", "employment_type", "employee_status", "is_active", "exclude_from_allocation", "remarks")})
    for row in source.allocations:
        if row.employee not in active_employees:
            continue
        doc.append("allocations", {"employee": row.employee, "employee_name": row.employee_name or frappe.db.get_value("Employee", row.employee, "employee_name"), "leave_type": row.leave_type, "leave_unit": row.leave_unit, "allocated_amount": row.allocated_amount, "from_date": doc.from_date, "to_date": doc.to_date, "allocation_status": "Pending", "legacy_employee_code": row.legacy_employee_code, "legacy_leave_type_code": row.legacy_leave_type_code, "migration_source": row.migration_source})
    doc.save()
    return {"source": previous, "employees": len(doc.employees), "allocations": len(doc.allocations)}


@frappe.whitelist()
def preview(name):
    doc = frappe.get_doc("Yearly Leave Allocation", name)
    doc.check_permission("read")
    errors = validate_master(doc, strict=False)
    positive = [row for row in doc.allocations if flt(row.allocated_amount) > 0]
    return {"year": doc.allocation_year, "employees": len([r for r in doc.employees if not r.exclude_from_allocation]), "allocations": len(doc.allocations), "day_rows": len([r for r in positive if r.leave_unit == "Days"]), "hour_rows": len([r for r in positive if r.leave_unit == "Hours"]), "ready": len(positive) - len(errors), "errors": errors}


@frappe.whitelist(methods=["POST"])
def create_supplemental_allocation(name, employee, from_date):
    source = frappe.get_doc("Yearly Leave Allocation", name)
    source.check_permission("read")
    if source.docstatus != 1:
        frappe.throw(_("A supplemental allocation can only be created from a submitted yearly allocation."))
    if not {"HR Manager", "System Manager"}.intersection(frappe.get_roles()):
        frappe.throw(_("Only an HR Manager can create supplemental allocations."), frappe.PermissionError)

    employee_doc = frappe.get_doc("Employee", employee)
    if employee_doc.company not in get_allowed_companies(source) or employee_doc.status != "Active":
        frappe.throw(_("Select an active employee from one of the companies configured on this yearly allocation."))
    start = getdate(from_date)
    if start < getdate(source.from_date) or start > getdate(source.to_date):
        frappe.throw(_("Allocation start date must be within the source allocation period."))

    supplemental = frappe.get_doc({
        "doctype": "Yearly Leave Allocation",
        "company": employee_doc.company,
        "allocation_year": source.allocation_year,
        "from_date": start,
        "to_date": source.to_date,
        "description": _("Supplemental allocation for {0}, based on {1}").format(employee_doc.employee_name, source.name),
    })
    supplemental.append("employees", {
        "employee": employee_doc.name,
        "employee_name": employee_doc.employee_name,
        "attendance_device_id": employee_doc.attendance_device_id,
        "department": employee_doc.department,
        "branch": employee_doc.branch,
        "designation": employee_doc.designation,
        "employment_type": employee_doc.employment_type,
        "employee_status": employee_doc.status,
        "is_active": 1,
    })
    leave_types = {}
    for row in source.allocations:
        leave_types.setdefault(row.leave_type, row.leave_unit)
    for leave_type, leave_unit in sorted(leave_types.items()):
        supplemental.append("allocations", {
            "employee": employee_doc.name,
            "employee_name": employee_doc.employee_name,
            "leave_type": leave_type,
            "leave_unit": leave_unit,
            "allocated_amount": 0,
            "from_date": start,
            "to_date": source.to_date,
            "allocation_status": "Pending",
        })
    supplemental.insert()
    return {"name": supplemental.name}
