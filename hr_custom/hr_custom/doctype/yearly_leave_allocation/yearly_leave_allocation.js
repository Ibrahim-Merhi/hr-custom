frappe.ui.form.on("Yearly Leave Allocation", {
  setup(frm) {
    frappe.dom.set_style(`
      .yla-inline-grid .btn-open-row { display: none !important; }
      .yla-inline-grid .grid-static-col[data-fieldname="allocated_amount"] { cursor: text; }
      .yla-status-cell { display: flex; align-items: center; gap: 6px; }
      .yla-status-cell .static-area { min-width: 0; flex: 1; }
      .yla-status-cell .yla-status { flex-shrink: 0; font-size: 11px; padding: 2px 6px; white-space: nowrap; }
    `);
    frm.set_query("company", () => ({ filters: { is_group: 0 } }));
    frm.set_query("company", "companies", () => ({ filters: { is_group: 0 } }));
    if (!frm.doc.company) frm.set_value("company", frappe.defaults.get_user_default("Company"));
  },
  allocation_year(frm) {
    if (!frm.doc.allocation_year || frm.doc.from_date || frm.doc.to_date) return;
    frm.set_value("from_date", `${frm.doc.allocation_year}-01-01`);
    frm.set_value("to_date", `${frm.doc.allocation_year}-12-31`);
  },
  refresh(frm) {
    clearTimeout(frm.allocation_status_timer);
    enable_employee_grid_search(frm);
    if (frm.doc.docstatus === 1) show_allowance_status(frm);
    frm.fields_dict.allocations?.grid?.wrapper?.addClass("yla-inline-grid");
    if (frm.doc.docstatus === 0 && !frm.is_new()) {
      frm.add_custom_button(__("Validate & Preview"), () => preview(frm));
    }
    if (frm.doc.docstatus === 1 && ["Failed", "Partially Completed"].includes(frm.doc.status)) {
      frm.add_custom_button(__("View Failed Reasons"), () => show_failed_reasons(frm));
    }
    if (frm.doc.docstatus === 1 && frm.doc.status !== "Processing" &&
        (frappe.user.has_role("HR Manager") || frappe.user.has_role("System Manager"))) {
      frm.fields_dict.employees.grid.cannot_add_rows = true;
      frm.fields_dict.employees.grid.cannot_delete_rows = true;
      frm.fields_dict.employees.grid.refresh();
      frm.add_custom_button(__("Fetch New Employees"), () => fetch_new_employees(frm));
      {
        frm.add_custom_button(__("Update Allocations"), () => {
          if (frm.is_dirty()) return frappe.msgprint(__("Save your changes first. Saving starts allocation processing automatically."));
          frappe.confirm(__("Recheck the linked allocations and generate missing balances for this year?"),
            () => call_action(frm, "hr_custom.services.yearly_leave_allocation.retry_generation"));
        });
      }
      frm.add_custom_button(__("Duplicate for Next Year"), async () => {
        const {message} = await yearly_action(frm, "duplicate_next_year");
        frappe.set_route("Form", frm.doctype, message);
      });
      frm.dashboard.set_headline_alert(__("Enter each employee’s allowance and click Update. Excluded employees receive no allowance."), "blue");
    }
    if (frm.doc.status === "Processing") {
      frm.dashboard.set_headline_alert(__("Standard Leave Allocations are being generated in the background."), "blue");
      watch_allocation_status(frm, frm.doc.name);
    }
  }
});

async function show_allowance_status(frm) {
  const doc = frm.doc;
  const {message} = await yearly_action(frm, "employee_allocation_status");
  if (frm.doc !== doc || frm.is_dirty()) return;
  const grid = frm.fields_dict.employees.grid;
  function paint() {
    for (const row of grid.grid_rows) {
      const status = message[row.doc.employee];
      if (!status) continue;
      const cell = row.columns.employee_status;
      if (!cell) continue;
      cell.addClass("yla-status-cell");
      cell.find(".yla-status").remove();
      cell.append($("<span>").addClass("yla-status indicator-pill " + status.color)
        .text(__(status.label) + (status.total ? ` ${status.count}/${status.total}` : "")));
    }
  }
  $(frm.wrapper).off("grid-row-render.yla").on("grid-row-render.yla", (_, row) => {
    if (row.grid === grid) paint();
  });
  paint();
}

function watch_allocation_status(frm, name) {
  frm.allocation_status_timer = setTimeout(async () => {
    if (cur_frm !== frm || frm.doc.name !== name || frm.doc.status !== "Processing") return;
    const {message} = await frappe.db.get_value(frm.doctype, name, "status");
    if (cur_frm !== frm || frm.doc.name !== name) return;
    if (message.status === "Processing" || frm.is_dirty()) {
      watch_allocation_status(frm, name);
      return;
    }
    await frm.reload_doc();
    if (frm.doc.status === "Completed") {
      frappe.show_alert({message: __("Allocations updated successfully"), indicator: "green"});
    }
  }, 5000);
}

function yearly_action(frm, action, args = {}) {
  return frappe.call({
    method: "hr_custom.hr_custom.doctype.yearly_leave_allocation.yearly_leave_allocation." + action,
    args: {name: frm.doc.name, ...args}, type: "POST", freeze: true
  });
}

async function fetch_new_employees(frm) {
  if (frm.is_dirty()) return frappe.msgprint(__("Save your changes first."));
  const {message: employees} = await yearly_action(frm, "new_employees");
  if (!employees.length) return frappe.msgprint(__("No new eligible employees found."));
  const dialog = new frappe.ui.Dialog({
    title: __("Fetch New Employees"), size: "large",
    fields: [{fieldtype: "HTML", fieldname: "preview"}],
    primary_action_label: __("Add Selected Employees"),
    async primary_action() {
      const selected = list.find("input:checked").map((_, input) => input.value).get();
      if (!selected.length) return frappe.msgprint(__("Select at least one employee."));
      await yearly_action(frm, "add_employees", {employees: JSON.stringify(selected)});
      dialog.hide();
      await frm.reload_doc();
    }
  });
  const list = dialog.fields_dict.preview.$wrapper;
  list.append($("<p>").text(__("New allowances start at zero. Enter amounts after adding employees.")));
  for (const employee of employees) {
    const row = $('<div class="d-flex justify-content-between align-items-center border-bottom py-2">');
    const label = $("<label>").append($('<input type="checkbox" checked>').val(employee.name));
    label.append(document.createTextNode(`  ${employee.employee_name} · ${employee.name}`));
    row.append(label, $('<button type="button" class="btn btn-default btn-sm">').text(__("Remove")).on("click", () => row.remove()));
    list.append(row);
  }
  dialog.show();
}

function enable_employee_grid_search(frm) {
  const grid = frm.fields_dict.employees?.grid;
  if (!grid || grid._employee_search_enabled) return;

  const native_filter = grid.get_data_based_on_fieldtype.bind(grid);
  grid.get_data_based_on_fieldtype = (df, data, value) => {
    if (df.fieldname !== "employee") {
      return native_filter(df, data, value);
    }

    const formatted_employee = frappe.format(data.employee, df, null, data);
    const displayed_employee = $("<div>").html(formatted_employee || "").text();
    const searchable_value = [
      data.employee,
      displayed_employee,
      data.employee_name,
      data.attendance_device_id,
    ].filter(Boolean).join(" ").toLowerCase();

    return searchable_value.includes(value) ? data : undefined;
  };
  grid._employee_search_enabled = true;
}

async function call_action(frm, method) {
  if (frm.is_dirty()) await frm.save();
  const full_method = method.includes(".") ? method : `hr_custom.hr_custom.doctype.yearly_leave_allocation.yearly_leave_allocation.${method}`;
  const response = await frappe.call({ method: full_method, args: { name: frm.doc.name }, freeze: true, freeze_message: __("Processing…") });
  // The server changes child tables outside the form's local document model.
  // Reload from the database, then explicitly repaint both grids.
  await frm.reload_doc();
  frm.refresh_fields(["employees", "allocations", "total_employees", "total_allocations", "status"]);
  frm.fields_dict.employees?.grid?.refresh();
  frm.fields_dict.allocations?.grid?.refresh();
  if (frm.doc.status === "Completed") {
    frappe.show_alert({ message: __("Allocations updated successfully"), indicator: "green" });
  }
  return response.message;
}

function show_failed_reasons(frm) {
  const failed = (frm.doc.allocations || []).filter(row => row.allocation_status === "Failed");
  if (!failed.length) {
    frappe.msgprint({ message: __("No failed allocation rows were found."), indicator: "green" });
    return;
  }
  const rows = failed.map(row => {
    const reason = frappe.utils.escape_html(String(row.error_message || __("No failure reason was recorded.")).replace(/<[^>]*>/g, ""));
    return `<tr><td>${row.idx}</td><td>${frappe.utils.escape_html(row.employee_name || row.employee || "")}</td><td>${frappe.utils.escape_html(row.leave_type || "")}</td><td>${reason}</td></tr>`;
  }).join("");
  frappe.msgprint({
    title: __("Failed Allocation Reasons"),
    wide: true,
    indicator: "red",
    message: `<p>${__("Correct the allocated amount directly in the table, or correct the employee/leave configuration, then use Retry Failed Allocations.")}</p><div class="table-responsive"><table class="table table-bordered"><thead><tr><th>${__("Row")}</th><th>${__("Employee")}</th><th>${__("Leave Type")}</th><th>${__("Reason")}</th></tr></thead><tbody>${rows}</tbody></table></div>`
  });
}

function new_employee_allocation(frm) {
  const dialog = new frappe.ui.Dialog({
    title: __("New Employee Allocation"),
    fields: [
      { fieldname: "employee", label: __("Employee"), fieldtype: "Link", options: "Employee", reqd: 1,
        get_query: () => ({ filters: { company: ["in", selected_companies(frm)], status: "Active" } }) },
      { fieldname: "from_date", label: __("Allocation Start Date"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today() }
    ],
    primary_action_label: __("Create Draft"),
    async primary_action(values) {
      const { message } = await frappe.call({
        method: "hr_custom.hr_custom.doctype.yearly_leave_allocation.yearly_leave_allocation.create_supplemental_allocation",
        args: { name: frm.doc.name, employee: values.employee, from_date: values.from_date },
        freeze: true,
        freeze_message: __("Creating supplemental allocation…")
      });
      dialog.hide();
      frappe.set_route("Form", "Yearly Leave Allocation", message.name);
    }
  });
  dialog.show();
}

function selected_companies(frm) {
  return [...new Set([frm.doc.company, ...(frm.doc.companies || []).map(row => row.company)].filter(Boolean))];
}

async function preview(frm) {
  await frm.save();
  const { message } = await frappe.call({ method: "hr_custom.hr_custom.doctype.yearly_leave_allocation.yearly_leave_allocation.preview", args: { name: frm.doc.name } });
  const errors = (message.errors || []).map(value => `<li>${frappe.utils.escape_html(value)}</li>`).join("");
  frappe.msgprint({ title: __("Allocation Preview"), wide: true, indicator: errors ? "orange" : "green", message: `<div class="row"><div class="col-sm-4"><b>${__("Employees")}</b><br>${message.employees}</div><div class="col-sm-4"><b>${__("Day allocations")}</b><br>${message.day_rows}</div><div class="col-sm-4"><b>${__("Hour allocations")}</b><br>${message.hour_rows}</div></div>${errors ? `<hr><b>${__("Issues to resolve")}</b><ul>${errors}</ul>` : `<hr>${__("Ready to generate: {0}", [message.ready])}`}` });
}

async function link_existing(frm) {
  if (frm.is_dirty()) await frm.save();
  const { message } = await frappe.call({
    method: "hr_custom.services.yearly_leave_allocation.link_existing_allocations",
    args: { name: frm.doc.name },
    freeze: true,
    freeze_message: __("Matching existing Leave Allocations…")
  });
  await frm.reload_doc();
  frm.refresh_field("allocations");
  const details = (message.unresolved || []).map(value => `<li>${frappe.utils.escape_html(value)}</li>`).join("");
  frappe.msgprint({
    title: __("Existing Allocations Linked"),
    indicator: message.ambiguous ? "orange" : "green",
    message: `<p>${__("Linked {0} exact allocation(s). {1} row(s) were already linked.", [message.linked, message.already_linked])}</p>${details ? `<p>${__("These rows need HR review because more than one exact record exists:")}</p><ul>${details}</ul>` : ""}`
  });
}

async function consolidate_duplicates(frm) {
  if (frm.is_dirty()) await frm.save();
  const { message } = await frappe.call({
    method: "hr_custom.services.yearly_leave_allocation.consolidate_duplicate_rows",
    args: { name: frm.doc.name },
    freeze: true,
    freeze_message: __("Consolidating duplicate allocation rows…")
  });
  await frm.reload_doc();
  frm.refresh_field("allocations");
  frappe.msgprint({
    title: __("Duplicate Rows Consolidated"),
    indicator: "green",
    message: __("Merged {0} duplicate group(s), removed {1} repeated row(s), and removed {2} replaced draft allocation(s).", [message.merged, message.removed_rows, message.removed_allocations])
  });
}
