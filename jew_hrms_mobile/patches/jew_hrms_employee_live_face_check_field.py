"""Employee.custom_live_face_check: switch the live face scan (turn head / blink) on for ONE employee's Mark In /
Mark Out while the rest of the site keeps the normal selfie. Read by liveness_service.active_for(); switched on the
Punch audit page, "Live check" tab (who may: site_config jew_hrms_live_check_hr / jew_hrms_live_check_heads), or on
the Employee form by a user with the role LIVE_ROLE.
The field is on permission level 1: HR roles may only SEE it; only LIVE_ROLE may change it on the form."""
import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

LIVE_ROLE = "JEW HRMS Live Check"
SEE_ROLES = ("System Manager", "HR Manager", "HR User", "JEW HRMS HR", "JEW HRMS Owner")


def execute():
	create_custom_fields(
		{
			"Employee": [
				{
					"fieldname": "custom_live_face_check",
					"label": "Live face check",
					"fieldtype": "Check",
					"default": "0",
					"permlevel": 1,
					"insert_after": "custom_face_approver_email",
					"description": "When ticked, this employee must turn their head (live scan) in the app before Mark In and Mark Out. "
					"Switched on the Punch audit page, Live check tab.",
				}
			]
		},
		update=True,
	)
	if not frappe.db.exists("Role", LIVE_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": LIVE_ROLE, "desk_access": 1}).insert(ignore_permissions=True)
	from frappe.permissions import add_permission, update_permission_property

	for role in SEE_ROLES:
		if frappe.db.exists("Role", role):
			add_permission("Employee", role, 1)
			update_permission_property("Employee", role, 1, "write", 0)
	add_permission("Employee", LIVE_ROLE, 1)
	update_permission_property("Employee", LIVE_ROLE, 1, "write", 1)
	frappe.clear_cache(doctype="Employee")
