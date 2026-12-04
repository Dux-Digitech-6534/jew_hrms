import frappe
from jew_hrms_mobile.rules import live as _hr_live
from frappe import _
from frappe.utils import flt, getdate

EARN = ("Basic", "House Rent Allowance", "Special Allowance")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.get("from_date") or not filters.get("to_date"):
		frappe.throw(_("From Date and To Date are required."))
	columns = [
		{"label": _("Employee"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 110},
		{"label": _("Employee Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 170},
		{"label": _("Designation"), "fieldname": "designation", "fieldtype": "Data", "width": 130},
		{"label": _("Project"), "fieldname": "project", "fieldtype": "Data", "width": 110},
		{"label": _("Site"), "fieldname": "site", "fieldtype": "Data", "width": 90},
		{"label": _("National Holiday"), "fieldname": "holiday", "fieldtype": "Data", "width": 150},
		{"label": _("Duty Date"), "fieldname": "duty_date", "fieldtype": "Date", "width": 100},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 160},
		{"label": _("Working Hours"), "fieldname": "hours", "fieldtype": "Float", "width": 90},
		{"label": _("Duty (days)"), "fieldname": "duty", "fieldtype": "Float", "width": 80},
		{"label": _("Daily Salary"), "fieldname": "daily", "fieldtype": "Currency", "width": 100},
		{"label": _("Rate"), "fieldname": "rate", "fieldtype": "Data", "width": 60},
		{"label": _("Holiday Compensation (2x)"), "fieldname": "total2x", "fieldtype": "Currency", "width": 130},
		{"label": _("Additional Payment (component)"), "fieldname": "extra", "fieldtype": "Currency", "width": 140},
		{"label": _("Salary Slip"), "fieldname": "slip", "fieldtype": "Link", "options": "Salary Slip", "width": 130},
	]
	if not int(_hr_live("proj.np26", frappe.conf.get("jew_np2_6j_rules")) or 0):
		return columns, []
	from jew_hrms_mobile import api as A
	f, t = getdate(filters.from_date), getdate(filters.to_date)
	hol = A._np26_national_holidays(f, t)
	data = []
	if not hol:
		return columns, data
	emps = frappe.get_all("Employee", filters={"status": "Active", "employee_name": ["like", "%" + (filters.get("employee_name") or "") + "%"]}, fields=["name", "employee_name", "designation", "branch"])
	for e in emps:
		if filters.get("employee") and e.name != filters.employee:
			continue
		if not A._np26_nhd_eligible(e.name):
			continue
		atts = frappe.get_all("Attendance", filters={"employee": e.name, "docstatus": 1, "attendance_date": ["in", list(hol)]}, fields=["attendance_date", "status", "working_hours"])
		if not atts:
			continue
		ssa = frappe.get_all("Salary Structure Assignment", filters={"employee": e.name, "docstatus": 1}, fields=["salary_structure"], order_by="from_date desc", limit=1)
		gross = 0.0
		if ssa:
			gross = sum(flt(r.amount) for r in frappe.get_doc("Salary Structure", ssa[0].salary_structure).earnings if r.salary_component in EARN)
		for a in atts:
			d = getdate(a.attendance_date)
			w = 0.5 if a.status == "Half Day" else (1.0 if a.status in ("Present", "Work From Home") else 0.0)
			days_in_month = (frappe.utils.get_last_day(d) - frappe.utils.get_first_day(d)).days + 1
			daily = gross / days_in_month if days_in_month else 0
			slip = frappe.db.get_value("Salary Slip", {"employee": e.name, "docstatus": 1, "start_date": ["<=", d], "end_date": [">=", d]}, "name")
			data.append({"employee": e.name, "employee_name": e.employee_name, "designation": e.designation, "project": "NP2", "site": e.branch or "Tikamgarh",
				"holiday": hol[d], "duty_date": d, "status": "National Holiday Duty (NHD)" if w else "Absent / No duty", "hours": flt(a.working_hours), "duty": w,
				"daily": round(daily, 2), "rate": "2x" if w else "", "total2x": round(2 * daily * w, 2), "extra": round(daily * w, 2), "slip": slip})
	data.sort(key=lambda r: (r["duty_date"], r["employee_name"]))
	return columns, data
