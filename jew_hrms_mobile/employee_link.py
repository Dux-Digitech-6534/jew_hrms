"""Keeps the app login with the person (29 Dec 2026).

The mobile app finds the employee through Employee.user_id. When two Employee records of one person are merged (payroll
record + app record), Frappe moves the punches and leaves to the remaining record but drops the fields of the merged one -
login, registered phone, project, Dept Head, shift. The person can still log in, but the app shows "Employee" and no Mark In.

Three protections, wired in hooks.py (Employee) and api.get_session_user:
  1. after_rename     - on a merge the app fields go to the remaining record, wherever that record has nothing.
  2. relink_lost_login - a login without an employee whose record was merged away is linked again when the app is opened
                        (merges from before this file, or a merge where step 1 failed).
  3. validate         - the login of an Active employee who marks attendance cannot be emptied by mistake.
Payroll fields (salary, PF, professional tax, dates) are never copied; a comment on the record says what was not copied.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, get_datetime, now_datetime

# moved only together with the login
PHONE_FIELDS = ("jew_phone_id", "jew_phone_info", "jew_phone_bound_on")
APP_FIELDS = (
	"personal_email", "company_email", "cell_number", "designation", "department", "branch", "reports_to",
	"custom_project", "custom_dept_head_email", "custom_face_approver_email", "custom_reports_direct_to_owner",
	"custom_face_self_register", "custom_live_face_check", "jew_location_optional",
	"default_shift", "holiday_list", "leave_approver", "expense_approver", "shift_request_approver", "attendance_device_id",
)
PAYROLL_FIELDS = ("professional_tax_applicable", "professional_tax_amount", "pf_applicable", "pf_amount", "tds_applicable", "tds_amount",
                  "date_of_joining", "bank_ac_no", "bank_name", "ifsc_code", "pan_number", "provident_fund_account", "payroll_cost_center")
APP_ROLES = ("Employee", "Employee Self Service")
NOT_FOUND_SECONDS = 600


def _logger():
	return frappe.logger("jew_hrms_mobile.employee_link", allow_site=True)


def _blank(value):
	return value in (None, "", 0, 0.0, "0")


def _same(a, b):
	return (a or "").strip().lower() == (b or "").strip().lower()


def _last_used(user):
	last = frappe.db.get_value("User", user, "last_active") if user else None
	return get_datetime(last) if last else None


def _login_to_take(src, cur):
	"""The login of the merged record, when the remaining record should get it: it has none, or one that was used less recently."""
	user = src.get("user_id")
	if _blank(user) or _same(user, cur.get("user_id")) or not frappe.db.get_value("User", user, "enabled"):
		return None
	if frappe.db.exists("Employee", {"user_id": user, "name": ["not in", [src.get("name"), cur.get("name")]]}):
		return None
	if _blank(cur.get("user_id")):
		return user
	mine, other = _last_used(user), _last_used(cur.get("user_id"))
	return user if mine and (not other or mine > other) else None


def carry_app_fields(src, target, note):
	"""Fill the empty app fields of Employee `target` from `src` (the merged record, a dict). Returns what was set."""
	cur = frappe.db.get_value("Employee", target, "*", as_dict=True)
	if not cur:
		return {}
	meta = frappe.get_meta("Employee")
	new = {}
	for field in APP_FIELDS:
		if field not in cur or _blank(src.get(field)) or not _blank(cur.get(field)):
			continue
		df = meta.get_field(field)
		if df and df.fieldtype == "Link" and not frappe.db.exists(df.options, src.get(field)):
			continue
		if field == "reports_to" and src.get(field) in (target, src.get("name")):
			continue
		new[field] = src.get(field)
	user = _login_to_take(src, cur)
	replaced = None
	if user:
		new["user_id"] = user
		replaced = cur.get("user_id") or None
		# the registered phone belongs to the login
		for field in PHONE_FIELDS:
			if field in cur and (replaced or _blank(cur.get(field))):
				new[field] = src.get(field) or None
	if not new:
		return {}
	if new.get("attendance_device_id"):   # unique column: the merged record still holds it at this moment
		frappe.db.set_value("Employee", src.get("name"), "attendance_device_id", None, update_modified=False)
	frappe.db.set_value("Employee", target, new)
	if user:
		_give_roles(user)
		frappe.cache().delete_value("jew_no_employee:" + user)
		frappe.clear_cache(user=user)

	labels = ", ".join(_label(meta, f) for f in new if f not in PHONE_FIELDS[1:])
	text = "{0} Taken over automatically: {1}.".format(note, labels)
	if replaced:
		text += " The login {0} was replaced because {1} is the one in use.".format(replaced, user)
	elif not _blank(src.get("user_id")) and not user and not _same(src.get("user_id"), cur.get("user_id")):
		text += " The login {0} was not taken over; this record keeps {1}.".format(src.get("user_id"), cur.get("user_id") or "no login")
	left = [_label(meta, f) for f in PAYROLL_FIELDS if f in cur and not _blank(src.get(f)) and _blank(cur.get(f))]
	if left:
		text += " NOT copied, please check: {0}.".format(", ".join(left))
	frappe.get_doc("Employee", target).add_comment("Info", text)
	_logger().info(json.dumps({"target": target, "from": src.get("name"), "set": sorted(new), "replaced_login": bool(replaced)}))
	return new


def _label(meta, field):
	df = meta.get_field(field)
	return (df.label if df else None) or field


def _give_roles(user):
	"""ERPNext removes these two roles when the User is saved while no employee is linked."""
	have = set(frappe.get_all("Has Role", filters={"parenttype": "User", "parent": user}, pluck="role"))
	need = [r for r in APP_ROLES if r not in have and frappe.db.exists("Role", r)]
	if need:
		doc = frappe.get_doc("User", user)
		doc.flags.ignore_permissions = True
		doc.add_roles(*need)


def after_rename(doc, method=None, old=None, new=None, merge=False):
	"""Employee after_rename. On a merge the old record still exists here; Frappe deletes it right after. Never stops the merge."""
	if not merge or not old or not new or old == new:
		return
	frappe.db.savepoint("jew_employee_link")
	try:
		src = frappe.db.get_value("Employee", old, "*", as_dict=True)
		if src:
			carry_app_fields(src, new, "{0} ({1}) was merged into this record.".format(old, src.get("employee_name")))
	except Exception:
		frappe.db.rollback(save_point="jew_employee_link")
		frappe.log_error(title="JEW HRMS: app login not taken over in a merge", message=frappe.get_traceback())


def _merged_into(name, depth=0):
	"""The record an Employee was merged into, followed through later merges."""
	row = frappe.db.sql("""select reference_name from `tabComment` where reference_doctype = 'Employee' and comment_type = 'Edit'
		and reference_name != %s and content like %s order by creation desc limit 1""", (name, "%<strong>" + name + "</strong>%"))
	if not row or depth > 5:
		return None
	target = row[0][0]
	return target if frappe.db.exists("Employee", target) else _merged_into(target, depth + 1)


def relink_lost_login(user):
	"""Employee doc for a login that lost its record in a merge, linked again; None when there is nothing to repair."""
	if not user or user in ("Guest", "Administrator"):
		return None
	key = "jew_no_employee:" + user
	if frappe.cache().get_value(key):
		return None
	try:
		for row in frappe.db.sql("""select deleted_name, data from `tabDeleted Document` where deleted_doctype = 'Employee'
				and data like %s order by creation desc limit 5""", ("%" + user + "%",), as_dict=True):
			src = frappe._dict(json.loads(row.data or "{}"))
			if not _same(src.get("user_id"), user):
				continue
			target = _merged_into(row.deleted_name)
			if not target:
				continue
			cur = frappe.db.get_value("Employee", target, ["status", "user_id"], as_dict=True)
			if cur.status != "Active" or not _blank(cur.user_id):
				continue
			src["name"] = row.deleted_name
			if carry_app_fields(src, target, "{0} ({1}) was merged into this record earlier.".format(row.deleted_name, src.get("employee_name"))).get("user_id"):
				frappe.db.commit()
				return frappe.get_doc("Employee", target)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="JEW HRMS: lost app login could not be linked again", message=frappe.get_traceback())
	frappe.cache().set_value(key, 1, expires_in_sec=NOT_FOUND_SECONDS)
	_logger().warning(json.dumps({"app_opened_without_employee": user}))
	return None


def validate(doc, method=None):
	"""Emptying User ID of somebody who marks attendance takes Mark In away from him: refuse it while he is Active."""
	before = doc.get_doc_before_save()
	if not before or _blank(before.get("user_id")) or not _blank(doc.get("user_id")) or doc.get("status") != "Active":
		return
	if not frappe.db.exists("Employee Checkin", {"employee": doc.name, "time": [">", add_days(now_datetime(), -30)]}):
		return
	frappe.throw(_("{0} marks attendance in the HRMS app with the login {1}. Without a User ID the app cannot show Mark In. "
	               "Enter the correct User ID, or first set the Status to Inactive / Left if the person has left.").format(
		frappe.bold(doc.get("employee_name") or doc.name), frappe.bold(before.get("user_id"))), title=_("User ID is needed for attendance"))
