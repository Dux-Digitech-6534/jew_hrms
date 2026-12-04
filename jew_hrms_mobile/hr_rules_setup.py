"""One-time setup for the HR Rules Center on ONE site (not run by migrate – patches.txt is untouched).

    bench --site erptest.duxdigitech.in execute jew_hrms_mobile.hr_rules_setup.run
"""
import frappe
from frappe.utils import nowdate

RULES_ADMIN = "JEW HRMS Rules Admin"
DOCTYPES = ["jew_hrms_rule_value", "jew_hrms_settings", "jew_rule_override", "jew_rules_change_log"]


def ensure_role():
	if not frappe.db.exists("Role", RULES_ADMIN):
		frappe.get_doc({"doctype": "Role", "role_name": RULES_ADMIN, "desk_access": 1}).insert(ignore_permissions=True)
		print("created role", RULES_ADMIN)


def sync():
	for dt in DOCTYPES:
		frappe.reload_doc("jew_hrms_mobile", "doctype", dt, force=True)
	frappe.reload_doc("jew_hrms_mobile", "page", "hr_rules_center", force=True)
	print("synced", DOCTYPES, "+ page hr-rules-center")


def seed():
	"""Write today's live values into JEW HRMS Settings and today's real exceptions as overrides. No behaviour change."""
	from jew_hrms_mobile import rules
	from jew_hrms_mobile.rules_registry import REGISTRY

	s = frappe.get_doc("JEW HRMS Settings")
	have = {x.rule_key for x in s.rule_values}
	added = 0
	for key, r in REGISTRY.items():
		if key in have:
			continue
		v, src = rules.global_value(key, with_source=True)
		s.append("rule_values", {"rule_key": key, "label": r.label, "value": rules.to_text(r, v)})
		added += 1
	s.flags.ignore_permissions = True
	s.save()
	print("settings rows added:", added)

	def override(key, level, target, value, reason):
		f = rules.LEVEL_FIELD[level]
		if frappe.db.exists("JEW Rule Override", {"rule_key": key, "level": level, f: target, "is_active": 1}):
			return 0
		frappe.get_doc({"doctype": "JEW Rule Override", "rule_key": key, "level": level, f: target, "value": value,
		                "from_date": nowdate(), "reason": reason, "is_active": 1}).insert(ignore_permissions=True)
		return 1

	n = 0
	if frappe.conf.get("jew_np2_6j_rules"):
		site_list = frappe.conf.get("jew_site_sunday_holiday_list") or ""
		for p in frappe.get_all("Project", filters={"project_name": ("in", ["NP II", "6J Chhatarpur"])}, pluck="name"):
			why = "Seed: NP2/6J rules (site_config jew_np2_6j_rules) as they work today"
			n += override("late.approved_until", "Project", p, "11:00", why)
			n += override("late.approved_early_from", "Project", p, "17:00", why)
			n += override("leave.hide_balance", "Project", p, "1", why)
			if site_list:
				n += override("sun.holiday_list", "Project", p, site_list, "Seed: site Sunday holiday list (jew_site_sunday_holiday_list)")
	for field, key, why in (("jew_location_optional", "mark.location_optional", "Seed: Employee checkbox 'Location Not Required'"),
	                        ("custom_live_face_check", "audit.live_check", "Seed: Employee checkbox 'Live face check'")):
		if not frappe.db.has_column("Employee", field):
			print("skip", key, "- Employee has no field", field)
			continue
		for e in frappe.get_all("Employee", filters={"status": "Active", field: 1}, pluck="name"):
			n += override(key, "Employee", e, "1", why)
	print("overrides added:", n)
	rules.clear_cache()


def run():
	ensure_role()
	frappe.db.commit()
	sync()
	frappe.db.commit()
	seed()
	frappe.db.commit()
	frappe.clear_cache()
	print("HR Rules Center ready")
