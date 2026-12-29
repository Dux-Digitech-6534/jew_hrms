import json
import math
import traceback
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.auth import LoginManager
from frappe.utils import add_days, add_to_date, cint, date_diff, flt, formatdate, get_datetime, get_first_day, get_last_day, get_system_timezone, getdate, now_datetime, today
from frappe.utils.file_manager import save_file

from time import perf_counter as _perf

from jew_hrms_mobile import face_approval as _face_approval
from jew_hrms_mobile.face_service import (
	decode_image,
	get_face_engine_status as face_engine_status,
	register_face,
	serialize_encoding,
	verify_encoding,
	verify_face,
)


ADMIN_ROLES = {"Administrator", "System Manager", "HR Manager", "HR User", "JEW HRMS Admin", "JEW HRMS Owner"}
OWNER_ROLES = {"Administrator", "System Manager", "JEW HRMS Owner"}
HR_ROLES = {"HR Manager", "HR User", "Leave Approver", "JEW HRMS HR"}
APPROVER_ROLES = ADMIN_ROLES | HR_ROLES
# Access to the JEW HRMS mobile ADMIN panel is limited to these app-specific
# roles only — deliberately NOT the broad ERP roles (System Manager, HR Manager,
# HR User, Leave Approver), which belong to the wider ERP and must not grant
# mobile-admin access.
JEW_ADMIN_ROLES = {"JEW HRMS Admin", "JEW HRMS HR", "JEW HRMS Owner"}
EMPLOYEE_ROLES = {"Employee", "JEW HRMS Employee"}
REQUIRED_LEAVE_TYPES = {
	"CL": "Casual Leave",
	"PL": "Privilege / Paid Leave",
	"SL": "Sick Leave",
	"LWP": "Leave Without Pay",
}
APPROVAL_STATUSES = {
	"draft": "Draft",
	"pending_dept_head": "Pending Department Head Approval",
	"pending_md": "Pending MD Approval",
	"pending_hr": "Pending HR Approval",
	"pending_admin": "Pending Admin Approval",  # legacy alias (older leaves), treated as HR-final
	"approved": "Approved",
	"rejected": "Rejected",
	"rejected_dept_head": "Rejected by Department Head",
	"rejected_md": "Rejected by MD",
	"rejected_hr": "Rejected by HR",
	"cancelled": "Cancelled",
}
# current_approval_level field values
LEAVE_LEVELS = {
	"not_started": "Not Started", "dept_head": "Department Head", "md": "MD",
	"hr": "HR", "completed": "Completed", "rejected": "Rejected", "cancelled": "Cancelled",
}
# Leave approvals (Dept Head / MD / HR) are NEVER auto-approved or auto-forwarded. While a leave waits at any stage the
# approver of THAT stage is e-mailed a reminder every LEAVE_REMINDER_EVERY_DAYS days until they approve or reject.
LEAVE_REMINDER_EVERY_DAYS = 3
# leave_email_action.py (www) imports this; email-link approval is disabled (app/Desk only).
EMAIL_ACTION_TOKEN_VALIDITY_DAYS = 3
CANCEL_ACTION_TOKEN_VALIDITY_DAYS = 7  # HR may take a few days to act on a cancellation request
# Casual Leave is capped at this many days per calendar month per employee.
CASUAL_LEAVE_MONTHLY_CAP = 2
CASUAL_LEAVE_TYPES = ("Casual Leave", "CL")
# Once an employee's combined Late Coming + Early Going count (auto-detected +
# self-service, approved/pending) reaches this many in a calendar month, an
# Approved self-service decision marks that day Half Day automatically.
LATE_EARLY_HALF_DAY_THRESHOLD = 5
# Self-service requests are hard-capped at this many PER TYPE per month (2 Late
# Coming AND, separately, 2 Early Going) — a 3rd request of either type is
# rejected outright at apply time, not just left for the Dept Head to decide.
# This is independent of LATE_EARLY_HALF_DAY_THRESHOLD above: real auto-detected
# late-arrivals (a separate system, not this apply_late_early request flow)
# still count toward that combined threshold and can still push a day to Half
# Day even once an employee has used up their 2+2 self-service requests.
LATE_EARLY_MONTHLY_REQUEST_CAP = 2
# Separate, stricter daily-lateness rule ("Late Arrival"): ANY check-in more than
# this many minutes after the employee's own shift start counts as one late day
# this month - independent of JEW Shift Attendance Policy.late_coming_grace_minutes
# (which is a much larger grace governing the formal "Late Coming" self-service/
# auto-detected allowance above). LATE_ARRIVAL_MONTHLY_ALLOWANCE days are fine;
# the (allowance + 1)th such day this month auto-marks that day Half Day, no HR
# review needed (see _evaluate_attendance_policy / mark_attendance).
LATE_ARRIVAL_GRACE_MINUTES = 15
LATE_ARRIVAL_MONTHLY_ALLOWANCE = 5
# Half Day is NOT charged for every single late day past the allowance - only on
# the 1st day past it (the 6th late day overall), then again every
# LATE_ARRIVAL_HALF_DAY_INTERVAL late days after that (9th, 12th, 15th, ...). Days
# in between (7th, 8th, 10th, 11th, ...) are recorded but stay "Warn Only" - no
# Half Day. Total Half Days for N late days (N >= 6) works out to
# 1 + (N - 6) // LATE_ARRIVAL_HALF_DAY_INTERVAL.
LATE_ARRIVAL_HALF_DAY_INTERVAL = 3
# An employee may back-date a leave application by up to this many days (e.g. they
# forgot to apply, or are applying the same morning for today) - beyond this
# window it's still blocked, same as before. See _initial_leave_stage for the
# same-day/backdated -> straight-to-HR routing this enables.
LEAVE_BACKDATE_ALLOWED_DAYS = 7


# HR Rules Center (Phase 2). A wired rule reads its value from the Rules Center ONLY when this site has
# site_config "jew_hr_rules_live": 1. Without that switch - or on any error - the constant above is used,
# exactly as before. rules.get() resolves Employee -> Project -> Company -> global value.
def _hr_rule(key, fallback, employee=None):
	if not frappe.conf.get("jew_hr_rules_live"):
		return fallback
	try:
		from jew_hrms_mobile import rules as _rules
		value = _rules.get(key, employee=employee)
		return fallback if value in (None, "") else value
	except Exception:
		frappe.log_error(title="HR Rules Center: {0}".format(key), message=traceback.format_exc())
		return fallback


def _rule_list(key, fallback):
	"""A list rule (emails / employee IDs). Anything that is not a non-empty list falls back to the built-in list."""
	v = _hr_rule(key, fallback)
	return list(v) if isinstance(v, (list, tuple)) and v else list(fallback)


def _num_text(n):
	"""2.0 -> '2', 2.5 -> '2.5' for user messages."""
	n = flt(n)
	return str(int(n)) if n == int(n) else str(n)


# HR Rules Center custom rules (rule_engine.py). Same switch as _hr_rule: without jew_hr_rules_live nothing runs.
# _rules_fire returns the message of an Active "Block it with a message" rule, else None. It never raises.
def _rules_on():
	return bool(frappe.conf.get("jew_hr_rules_live"))


def _re():
	from jew_hrms_mobile import rule_engine
	return rule_engine


def _rules_fire(trigger, employee, ctx_fn, ref_doctype=None, ref_name=None, **kw):
	if not _rules_on():
		return None
	try:
		return (_re().fire(trigger, employee, ctx_fn, ref_doctype, ref_name, **kw) or {}).get("blocked")
	except Exception:
		frappe.log_error(title="JEW HRMS rule engine hook failed", message=traceback.format_exc())
		return None
# Every leave application gets a ready-to-post WhatsApp message (see _leave_whatsapp_payload). The app copies it and
# opens this group; the employee pastes and taps Send. Override per site with site_config key
# "jew_hrms_leave_whatsapp_group_url" (set it to "" to switch the WhatsApp step off).
LEAVE_WHATSAPP_GROUP_URL = "https://chat.whatsapp.com/H8CdtNkbaje89BBsoWutIl"
POLICY_ACTIONS = {"Warn Only", "Regularization Required", "Mark Half Day", "Mark LWP", "Block Attendance"}


def _ok(data=None, message="success", code="success"):
	out = {"ok": True, "success": True, "message": message, "code": code, "error": None}
	if data is not None:
		out.update(data)
		out["data"] = data
	return out


def _fail(message, code="error", data=None):
	out = {"ok": False, "success": False, "message": message, "code": code, "error": code}
	if data is not None:
		out.update(data)
		out["data"] = data
	return out


def _attendance_logger():
	return frappe.logger("jew_hrms_mobile.attendance", allow_site=True)


# Punch attempts the server turned away. The site logger keeps only ERROR and above, so these are written at that level to
# their own file - sites/<site>/logs/jew_hrms_mobile.punch_rejects.log - and HR / IT can see who was refused, where
# (latitude, longitude, GPS accuracy, nearest site, distance) and why.
PUNCH_REJECT_STAGES = {"geofence_failed", "location_not_assigned", "face_template_missing", "face_verification_failed",
	"face_image_missing", "liveness_failed", "attendance_sequence_blocked", "inactive_employee", "employee_resolution_failed",
	"duplicate_checkin_blocked", "phone_time_mismatch", "mock_gps_blocked", "shared_device_blocked", "lookalike_blocked", "out_too_soon", "new_phone_blocked", "sface_other_employee"}
# Mark In / Mark Out is refused when the phone clock differs from the server clock by more than this many seconds
# (phone date / time set by hand to hide coming late or leaving early).
PHONE_TIME_MAX_DIFF_SECONDS = 300


def _log_attendance_debug(stage, context):
	safe = dict(context or {})
	safe["stage"] = stage
	_attendance_logger().info(json.dumps(safe, default=str, sort_keys=True))
	if stage in PUNCH_REJECT_STAGES:
		try:
			safe.pop("exception", None)
			frappe.logger("jew_hrms_mobile.punch_rejects", allow_site=True).error(json.dumps(safe, default=str, sort_keys=True))
		except Exception:
			pass


def _roles(user=None):
	return set(frappe.get_roles(user or frappe.session.user))


def _has_any(roles, user=None):
	return bool(_roles(user).intersection(set(roles)))


def _is_admin(user=None):
	return _has_any(ADMIN_ROLES, user)


def _is_owner(user=None):
	return _has_any(OWNER_ROLES, user)


def _is_hr(user=None):
	return _has_any(HR_ROLES, user)


def _is_approver(user=None):
	return _has_any(APPROVER_ROLES, user)


def _can_access_admin(user=None):
	"""True only for the JEW HRMS mobile admin roles (not broad ERP roles)."""
	return _has_any(JEW_ADMIN_ROLES, user)


def _require_login():
	if not frappe.session.user or frappe.session.user == "Guest":
		frappe.throw(_("Login required"), frappe.PermissionError)


def _require_admin():
	_require_login()
	if not _can_access_admin():
		frappe.throw(_("Permission denied"), frappe.PermissionError)


def _require_approver():
	_require_login()
	if not _can_access_admin():
		frappe.throw(_("Permission denied"), frappe.PermissionError)


def _require_employee_directory_access():
	_require_login()
	if not _can_access_admin():
		return _fail("You do not have permission.", "permission_denied")
	return None


def _require_owner():
	_require_login()
	if not _is_owner():
		frappe.throw(_("Permission denied"), frappe.PermissionError)


# ---- HOD scope: a Department Head who is NOT HR / MD / System Manager sees and manages ONLY his own staff in every
# section of the app, even when he also holds the JEW HRMS Admin role (Bharat Jha: NP II + 6J Chhatarpur). His staff =
# his team tree (+ NP2/6J for the named attendance editors, see _attendance_team_names) + every active employee of the
# projects set for him in site_config "jew_hod_projects" (or "jew_punch_audit_user_projects") + his own record.
HOD_UNSCOPED_ROLES = {"Administrator", "System Manager", "JEW HRMS HR", "JEW HRMS Owner", "HR Manager", "HR User"}


def _hod_projects(user):
	for key in ("jew_hod_projects", "jew_punch_audit_user_projects"):
		m = frappe.conf.get(key) or {}
		if isinstance(m, dict):
			for k, v in m.items():
				if str(k).lower() == str(user).lower() and v:
					return [str(x) for x in (v if isinstance(v, (list, tuple)) else [v])]
	return []


def _hod_scope(user=None):
	"""None = no limit. Otherwise the set of Employee names this user may see / manage."""
	u = user or frappe.session.user
	if not u or u in ("Administrator", "Guest"):
		return None
	cache = getattr(frappe.local, "jew_hod_scope_cache", None)
	if cache is None:
		cache = {}
		frappe.local.jew_hod_scope_cache = cache
	if u in cache:
		return cache[u]
	out = None
	if not _has_any(HOD_UNSCOPED_ROLES, u) and _is_any_dept_head(u):
		names = set(_attendance_team_names(u))
		projects = _hod_projects(u)
		if projects:
			names |= set(frappe.get_all("Employee", filters={"status": "Active", "custom_project": ["in", projects]}, pluck="name"))
		own = _get_employee_for_user(u)
		if own:
			names.add(own.name)
		out = names
	cache[u] = out
	return out


def _in_hod_scope(employee, user=None):
	scope = _hod_scope(user)
	return scope is None or (employee in scope)


def _employee_fields():
	return {df.fieldname for df in frappe.get_meta("Employee").fields}


def _get_employee_for_user(user=None):
	user = user or frappe.session.user
	fields = _employee_fields()
	for fieldname in ("user_id", "prefered_email", "company_email", "personal_email"):
		if fieldname not in fields:
			continue
		name = frappe.db.get_value("Employee", {fieldname: user}, "name")
		if name:
			return frappe.get_doc("Employee", name)
	if frappe.db.exists("Employee", user):
		return frappe.get_doc("Employee", user)
	return None


def _employee_companies_for_user(user=None):
	"""Distinct companies across all Active Employee records matching this user
	(via user_id/prefered_email/company_email/personal_email, or Employee.name ==
	user). Used to guard against ever misattributing attendance to the wrong
	company if one login somehow ends up linked to employees in more than one."""
	user = user or frappe.session.user
	fields = _employee_fields()
	names = set()
	for fieldname in ("user_id", "prefered_email", "company_email", "personal_email"):
		if fieldname not in fields:
			continue
		for n in frappe.get_all("Employee", filters={fieldname: user, "status": "Active"}, pluck="name"):
			names.add(n)
	if frappe.db.get_value("Employee", user, "status") == "Active":
		names.add(user)
	companies = set()
	for n in names:
		c = frappe.db.get_value("Employee", n, "company")
		if c:
			companies.add(c)
	return companies


def _get_current_employee():
	_require_login()
	employee = _get_employee_for_user()
	if not employee:
		frappe.throw(_("No Employee is mapped with this user. Please contact HR."), frappe.PermissionError)
	return employee


def _require_employee(employee=None):
	current = _get_current_employee()
	if employee and employee != current.name and not (_is_admin() and _in_hod_scope(employee)):
		frappe.throw(_("Not permitted for this employee"), frappe.PermissionError)
	return frappe.get_doc("Employee", employee) if employee and employee != current.name else current


def _employee_payload(employee):
	fields = _employee_fields()
	def val(fieldname):
		return employee.get(fieldname) if fieldname in fields else None

	return {
		"employee": employee.name,
		"employee_id": employee.name,
		"employee_name": employee.employee_name or employee.name,
		"user_id": val("user_id"),
		"company": val("company"),
		"department": val("department"),
		"designation": val("designation"),
		"branch": val("branch"),
		"default_shift": val("default_shift"),
		"holiday_list": val("holiday_list"),
		"status": val("status") or "Active",
		"image": val("image"),
		"cell_number": val("cell_number"),
		"personal_email": val("personal_email"),
		"company_email": val("company_email"),
	}


def _haversine_m(lat1, lon1, lat2, lon2):
	lat1, lon1, lat2, lon2 = map(float, [lat1, lon1, lat2, lon2])
	radius_m = 6371000
	dlat = math.radians(lat2 - lat1)
	dlon = math.radians(lon2 - lon1)
	a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
	return 2 * radius_m * math.asin(math.sqrt(a))


def _active_face(employee):
	name = frappe.db.get_value("JEW Employee Face", {"employee": employee, "is_active": 1}, "name", order_by="modified desc")
	return frappe.get_doc("JEW Employee Face", name) if name else None


def _save_face_image(employee, face_image, attached_to_name=None):
	file_doc = save_file(
		f"{employee}-face.jpg",
		decode_image(face_image),
		"JEW Employee Face",
		attached_to_name or employee,
		is_private=1,
	)
	return file_doc.file_url


def _verify_face(employee, face_image, encoding=None, with_encoding=False):
	profile = _active_face(employee)
	if not profile:
		return False, {"code": "face_not_registered", "message": "Face is not registered."}
	if encoding is not None:
		# active live scan already produced the encoding of the frame it chose - just compare
		result = verify_encoding(employee, encoding, profile.face_encoding or profile.face_template or "[]")
		if with_encoding:
			result["_encoding"] = encoding
		return bool(result.get("ok")), result
	if not face_image:
		return False, {"code": "no_face_detected", "message": "Start scan and keep your face inside the frame."}
	result = verify_face(employee, face_image, profile.face_encoding or profile.face_template or "[]", return_encoding=with_encoding)
	return bool(result.get("ok")), result


# ---- Someone else's face: look-alike check (10 Dec 2026) -----------------------------------------------------------------------
# The face check alone only asks "is this face close enough to the employee who is punching?". On 10 Dec Vinayak Badodiya marked
# Vishnu Dangi's IN on Vishnu's own phone with his own face (0.57 to Vishnu, 0.27 to himself - the two look alike to the model).
# Every punch face is now also compared with all registered faces of active employees: when it is clearly closer to ANOTHER
# employee (by Rules Center "a.lookalike_gap") than to the one punching, Rules Center "a.lookalike" decides - Block (punch
# refused) / Flag only (punch allowed) - and the Dept Head(s) are alerted either way. A few ms per punch (numpy, ~170 faces).
LOOKALIKE_GAP = 0.15
_FACE_MATRIX = {"sig": None, "ids": [], "matrix": None}


def _registered_face_matrix():
	"""(employee ids, N x 128 matrix) of the active registered faces of active employees - rebuilt only when faces change."""
	import numpy as np
	q = """from `tabJEW Employee Face` f join `tabEmployee` e on e.name = f.employee where f.is_active = 1 and e.status = 'Active'"""
	sig = frappe.db.sql("select count(*), max(f.modified) " + q)[0]
	sig = (sig[0], str(sig[1]))
	if _FACE_MATRIX["sig"] != sig:
		ids, vecs = [], []
		for r in frappe.db.sql("select f.employee, f.face_encoding, f.face_template " + q, as_dict=True):
			try:
				v = np.array(json.loads(r.face_encoding or r.face_template or "[]"), dtype="float64")
			except Exception:
				continue
			if v.shape == (128,):
				ids.append(r.employee)
				vecs.append(v)
		_FACE_MATRIX.update({"sig": sig, "ids": ids, "matrix": np.stack(vecs) if vecs else None})
	return _FACE_MATRIX["ids"], _FACE_MATRIX["matrix"]


def _lookalike_other(employee, encoding, own_distance):
	"""(other employee, distance) when this punch face is clearly closer to another active employee's registered face than to
	the punching employee's own (own_distance), and within the face match limit; else None."""
	if encoding is None or own_distance in (None, ""):
		return None
	import numpy as np
	ids, matrix = _registered_face_matrix()
	if matrix is None:
		return None
	d = np.linalg.norm(matrix - np.array(encoding, dtype="float64"), axis=1)
	other, other_d = None, None
	for i in np.argsort(d):
		if ids[i] != employee:
			other, other_d = ids[i], float(d[i])
			break
	if other is None:
		return None
	from jew_hrms_mobile.face_service import _face_tolerance
	gap = flt(_hr_rule("a.lookalike_gap", LOOKALIKE_GAP)) or LOOKALIKE_GAP
	if other_d <= _face_tolerance() and other_d < flt(own_distance) - gap:
		return other, round(other_d, 4)
	return None


def _assigned_locations(employee):
	assignments = frappe.get_list(
		"JEW Employee Location Assignment",
		filters={"employee": employee, "is_active": 1},
		fields=["name", "location", "radius_meter"],
		ignore_permissions=True,
	)
	locations = []
	for assignment in assignments:
		location = frappe.db.get_value(
			"JEW Attendance Location",
			{"name": assignment.location, "is_active": 1},
			["name", "location_name", "latitude", "longitude", "default_radius_meter"],
			as_dict=True,
		)
		if not location:
			continue
		location.radius_meter = assignment.radius_meter or location.default_radius_meter or 100
		location.assignment = assignment.name
		locations.append(location)
	return locations


def _location_optional(employee):
	"""True when HR ticked 'Location Not Required for Attendance' on the employee: Mark In / Out then works with no
	assigned location and without GPS (no geofence check)."""
	try:
		return bool(frappe.db.get_value("Employee", employee, "jew_location_optional"))
	except Exception:
		return False


def _geofence_result(employee, latitude, longitude):
	if _location_optional(employee):
		return {"allowed": True, "code": "location_optional", "message": "Location not required for this employee."}
	if latitude in (None, "") or longitude in (None, ""):
		return {"allowed": False, "code": "outside_location", "message": "Location is required."}
	locations = _assigned_locations(employee)
	if not locations:
		return {"allowed": False, "code": "location_not_assigned", "message": _location_missing_message(employee)}
	nearest = None         # nearest centre overall (used for the "outside" message)
	nearest_inside = None  # nearest location whose OWN radius contains the point
	for location in locations:
		distance = _haversine_m(latitude, longitude, location.latitude, location.longitude)
		item = {
			"name": location.name,
			"location_name": location.location_name,
			"distance_meter": round(distance, 2),
			"radius_meter": location.radius_meter,
			"allowed": distance <= float(location.radius_meter),
		}
		if nearest is None or item["distance_meter"] < nearest["distance_meter"]:
			nearest = item
		if item["allowed"] and (nearest_inside is None or item["distance_meter"] < nearest_inside["distance_meter"]):
			nearest_inside = item
	# Being inside ANY assigned geofence is enough. Judging only the single nearest centre
	# wrongly rejects a point that lies inside a larger-radius site whenever a smaller-radius
	# site's centre happens to be closer (overlapping Office / Indore office / Palda sites).
	if nearest_inside:
		return {"allowed": True, "code": "success", "nearest_location": nearest_inside}
	return {"allowed": False, "code": "outside_location", "message": "Outside assigned geofence.", "nearest_location": nearest}


def _today_checkins(employee):
	return frappe.get_list(
		"Employee Checkin",
		filters={"employee": employee, "time": ["between", [f"{today()} 00:00:00", f"{today()} 23:59:59"]]},
		fields=["name", "log_type", "time"],
		order_by="time asc",
		ignore_permissions=True,
	)


def _mock_gps_reason(employee, latitude, longitude, accuracy):
	"""Fake-location apps send the SAME exact point (7 decimals) day after day with a tiny accuracy (often exactly 1 m).
	Real GPS never lands on the identical point on two different days. Returns a short reason, or None.
	HR Rules Center: "mark.mock_gps" (Block / Flag only) and "a.mock_acc" (accuracy limit, metres)."""
	try:
		if str(_hr_rule("mark.mock_gps", "Block", employee) or "Block") != "Block":
			return None
		lat, lng = flt(latitude), flt(longitude)
		if not lat or not lng or accuracy in (None, ""):
			return None
		hard = flt(_hr_rule("a.mock_hard", 1, employee))
		if hard > 0 and 0 < flt(accuracy) <= hard:
			return "GPS accuracy {0} m".format(round(flt(accuracy), 2))
		if flt(accuracy) > flt(_hr_rule("a.mock_acc", 3, employee) or 3):
			return None
		hit = frappe.db.sql(
			"""select time from `tabEmployee Checkin` where employee = %s and time >= %s and time < %s
			and abs(latitude - %s) < 0.00000006 and abs(longitude - %s) < 0.00000006 order by time desc limit 1""",
			(employee, add_days(today(), -60), today(), lat, lng))
		return "same exact point as on {0}".format(get_datetime(hit[0][0]).strftime("%d-%m-%Y")) if hit else None
	except Exception:
		frappe.log_error(title="JEW HRMS mock GPS check failed", message=traceback.format_exc())
		return None


def _device_other_employee(employee, device_id):
	"""The latest OTHER employee who punched from this app device id within "mark.device_days" days, or None."""
	try:
		days = cint(_hr_rule("mark.device_days", 30, employee))
		import re as _re_mod
		dev = _re_mod.sub(r"[^A-Za-z0-9_-]", "", str(device_id or ""))[:64]
		if days <= 0 or not dev or not frappe.db.table_exists("JEW Punch Audit"):
			return None
		r = frappe.db.sql(
			"""select employee, employee_name from `tabJEW Punch Audit` where device_id = %s and employee != %s and punch_time >= %s
			order by punch_time desc limit 1""", (dev, employee, add_days(today(), -days)), as_dict=True)
		return r[0] if r else None
	except Exception:
		frappe.log_error(title="JEW HRMS shared device check failed", message=traceback.format_exc())
		return None


# ---- Phone binding (10 Dec 2026) ------------------------------------------------------------------------------------------------
# Every employee punches from ONE registered phone (the app's device id). The first phone is bound automatically (at go-live:
# the phone each employee used most in the last 30 days; new staff: their first punch). A punch from any other phone - a new
# phone, the ID logged in on someone else's phone, or the app's data cleared - is refused and a request goes to the employee's
# Dept Head (app: Phone approvals) and HR by mail; once approved, that phone becomes the registered one.
# Rules Center "mark.phone_binding" (on; can be switched off per employee / project).
PHONE_FIELDS = ("jew_phone_id", "jew_phone_info", "jew_phone_bound_on", "jew_phone_request_id", "jew_phone_request_info", "jew_phone_request_on")
PHONE_NOT_REGISTERED_MSG = ("This is not your registered phone. A request to use this phone has been sent to your Dept Head and HR. "
                            "You can mark attendance from it after approval, or use your registered phone.")


def ensure_phone_fields():
	"""One-time / idempotent: the Employee fields that hold the registered phone and a pending new-phone request."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
	f = lambda name, label, ftype, after: {"fieldname": name, "label": label, "fieldtype": ftype, "read_only": 1, "no_copy": 1, "insert_after": after}
	create_custom_fields({"Employee": [
		{"fieldname": "jew_phone_section", "label": "Attendance phone", "fieldtype": "Section Break", "insert_after": "user_id", "collapsible": 1},
		f("jew_phone_id", "Registered phone (app id)", "Data", "jew_phone_section"),
		f("jew_phone_info", "Registered phone", "Data", "jew_phone_id"),
		f("jew_phone_bound_on", "Registered on", "Datetime", "jew_phone_info"),
		f("jew_phone_request_id", "New phone waiting for approval (app id)", "Data", "jew_phone_bound_on"),
		f("jew_phone_request_info", "New phone waiting for approval", "Data", "jew_phone_request_id"),
		f("jew_phone_request_on", "New phone requested on", "Datetime", "jew_phone_request_info"),
	]}, update=True)


def _phone_ready():
	try:
		return frappe.db.has_column("Employee", "jew_phone_id")
	except Exception:
		return False


def _clean_device(device_id):
	import re as _re_mod
	return _re_mod.sub(r"[^A-Za-z0-9_-]", "", str(device_id or ""))[:64]


def _phone_label(user_agent=None):
	"""Short phone description from the browser's user agent, e.g. 'Android 14 · Chrome 131 · V2502' / 'iPhone · iOS 18.7'."""
	import re as _re_mod
	ua = str(user_agent or "")
	parts = []
	m = _re_mod.search(r"Android ([\d.]+);\s*([^;)]+)", ua)
	if m:
		parts += ["Android " + m.group(1), m.group(2).replace("Build", "").strip()]
	elif "iPhone" in ua:
		m = _re_mod.search(r"OS ([\d_]+)", ua)
		parts += ["iPhone", "iOS " + m.group(1).replace("_", ".") if m else "iOS"]
	m = _re_mod.search(r"(Chrome|CriOS|Firefox|Version)/([\d]+)", ua)
	if m:
		parts.append(("Safari" if m.group(1) == "Version" else m.group(1)) + " " + m.group(2))
	return " · ".join(p for p in parts if p)[:140] or ua[:140]


def _phone_check(employee_doc, device_id):
	"""None = this phone may punch. A message = refused (not the registered phone; request sent)."""
	dev = _clean_device(device_id)
	if not dev or not _phone_ready() or not cint(_hr_rule("mark.phone_binding", 1, employee_doc.name)):
		return None
	row = frappe.db.get_value("Employee", employee_doc.name, ["jew_phone_id", "jew_phone_request_id", "jew_phone_info"], as_dict=True) or {}
	try:
		ua = frappe.get_request_header("User-Agent") or ""
	except Exception:
		ua = ""
	if not row.get("jew_phone_id"):
		frappe.db.set_value("Employee", employee_doc.name, {"jew_phone_id": dev, "jew_phone_info": _phone_label(ua), "jew_phone_bound_on": now_datetime()},
		                    update_modified=False)
		return None
	if row.get("jew_phone_id") == dev:
		return None
	_record_phone_request(employee_doc, dev, ua, row)
	return PHONE_NOT_REGISTERED_MSG


def _record_phone_request(employee_doc, dev, ua=None, row=None):
	"""Keep this phone as the employee's pending new-phone request and mail the Dept Head + HR (once a day per phone)."""
	row = row or frappe.db.get_value("Employee", employee_doc.name, ["jew_phone_id", "jew_phone_request_id", "jew_phone_info"], as_dict=True) or {}
	if row.get("jew_phone_request_id") != dev:
		frappe.db.set_value("Employee", employee_doc.name, {"jew_phone_request_id": dev, "jew_phone_request_info": _phone_label(ua),
		                                                     "jew_phone_request_on": now_datetime()}, update_modified=False)
	frappe.db.commit()
	_phone_request_mail(employee_doc, row.get("jew_phone_info"), _phone_label(ua), dev)


# ---- Login lock (10 Dec 2026): the app cannot even be LOGGED IN on a phone / browser that is not the employee's registered phone
# (incognito, another browser and cleared app data all get a new app id). Two rules, both in login() and get_session_user() (an
# open session on a wrong phone is logged out the next time the app opens):
#   1. the registered phone of ANOTHER employee - refused for everybody (only the "Administrator" account is exempt); mailed
#   2. not the own registered phone - refused, and a new-phone request goes to the Dept Head + HR. Dept Heads, HR, admins and
#      System Managers are exempt from THIS rule only (they open the app on a laptop for approvals); their punches still need
#      their registered phone. Rules Center "mark.phone_login_lock" (on; per employee).
PHONE_LOGIN_MSG = ("This ID can be used only on its registered phone. A request to use this phone has been sent to your Dept Head and HR - "
                   "you can log in here after approval, or use your registered phone.")
PHONE_OF_OTHER_MSG = "This phone is registered to another employee. Log in only with your own ID on your own phone."
LOGIN_LOCK_EXEMPT_ROLES = {"JEW HRMS Admin", "JEW HRMS HR", "JEW HRMS Owner", "System Manager"}


APP_RELOAD_MSG = "Please close the app fully, open it again and try again."


def _device_main_user(dev, employee, days=30):
	"""The OTHER employee who punched most from this app id in the last `days` days, when that is more than this employee did
	(the phone is mainly someone else's), else None. A phone borrowed once by a colleague still counts as its owner's."""
	try:
		rows = frappe.db.sql("""select employee, max(employee_name) employee_name, count(*) n from `tabJEW Punch Audit`
			where device_id = %s and punch_time >= %s group by employee order by n desc""", (dev, add_days(today(), -days)), as_dict=True)
		if not rows:
			return None
		mine = next((r.n for r in rows if r.employee == employee), 0)
		top = rows[0]
		return top if top.employee != employee and top.n > mine else None
	except Exception:
		frappe.log_error(title="JEW HRMS device main user check failed", message=traceback.format_exc())
		return None


def _login_phone_block(user, device_id):
	"""(message, code) when this user may not use the app on this phone / browser, else None."""
	try:
		dev = _clean_device(device_id)
		if not user or user in ("Administrator", "Guest") or not _phone_ready():
			return None
		emp = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, ["name", "jew_phone_id"], as_dict=True)
		if not emp or not cint(_hr_rule("mark.phone_login_lock", 1, emp.name)):
			return None
		if not dev:
			# no app id = an app page from before the lock (or a hand-made call): it cannot prove the phone. Every current app
			# sends one (0 punches without it in 7 days) - reopening the app loads the new page. Exempt users as below.
			if emp.jew_phone_id and not (set(frappe.get_roles(user)) & LOGIN_LOCK_EXEMPT_ROLES or _is_any_dept_head(user)):
				return APP_RELOAD_MSG, "app_reload_needed"
			return None
		other = frappe.db.get_value("Employee", {"status": "Active", "jew_phone_id": dev, "name": ["!=", emp.name]}, ["name", "employee_name"], as_dict=True)
		if other:
			_fraud_alert(frappe.get_doc("Employee", emp.name), "shared_phone", "Tried to LOG IN to the app on the registered phone of {0} ({1}). The login was refused.".format(
				other.employee_name, other.name), details={"Phone (app id)": dev})
			return PHONE_OF_OTHER_MSG, "phone_of_other_employee"
		exempt = bool(set(frappe.get_roles(user)) & LOGIN_LOCK_EXEMPT_ROLES or _is_any_dept_head(user))
		if not emp.jew_phone_id and not exempt and cint(_hr_rule("mark.phone_binding", 1, emp.name)):
			# 11 Dec 2026: no registered phone yet (new staff, or after the one-time reset) - the phone of this FIRST login / app open
			# becomes the registered phone, unless it is mainly another employee's phone (most punches from it in 30 days).
			# From then on a different phone needs the Dept Head / HR approval for login AND punches.
			main = _device_main_user(dev, emp.name)
			if main:
				_fraud_alert(frappe.get_doc("Employee", emp.name), "shared_phone", "Tried to LOG IN to the app on the phone that {0} ({1}) uses for attendance. The login was refused.".format(
					main.employee_name, main.employee), details={"Phone (app id)": dev})
				return PHONE_OF_OTHER_MSG, "phone_of_other_employee"
			try:
				ua = frappe.get_request_header("User-Agent") or ""
			except Exception:
				ua = ""
			frappe.db.set_value("Employee", emp.name, {"jew_phone_id": dev, "jew_phone_info": _phone_label(ua), "jew_phone_bound_on": now_datetime(),
			                                           "jew_phone_request_id": None, "jew_phone_request_info": None, "jew_phone_request_on": None}, update_modified=False)
			frappe.db.commit()
			return None
		if emp.jew_phone_id and emp.jew_phone_id != dev and not exempt:
			try:
				ua = frappe.get_request_header("User-Agent") or ""
			except Exception:
				ua = ""
			_record_phone_request(frappe.get_doc("Employee", emp.name), dev, ua)
			return PHONE_LOGIN_MSG, "device_not_registered"
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS login phone check failed")
	return None


def _phone_request_mail(employee_doc, old_info, new_info, dev):
	"""Mail the Dept Head + HR (once a day per employee and phone) and put a notice in the Dept Head's app."""
	try:
		key = "jew_phone_req_mail:{0}:{1}:{2}".format(employee_doc.name, dev, today())
		if frappe.cache().get_value(key):
			return
		frappe.cache().set_value(key, 1, expires_in_sec=26 * 3600)
		_alert_dept_head(employee_doc, "New phone approval - your staff", "{0} ({1}) tried to mark attendance from a new phone ({2}). Approve or reject it in Admin > Phone approvals.".format(
			employee_doc.employee_name, employee_doc.name, new_info or "unknown phone"))
		to = []
		head = _employee_dept_head_email(employee_doc)
		for em in ([head] if head else []) + list(_hr_emails() or []):
			if em and "@" in em and em.lower() not in [x.lower() for x in to]:
				to.append(em)
		if not to:
			return
		esc = frappe.utils.escape_html
		msg = ("<p><b>New phone approval needed</b></p><table style='font-size:13px'>"
		       "<tr><td style='color:#64707a;padding-right:10px'>Employee</td><td><b>{0} ({1})</b></td></tr>"
		       "<tr><td style='color:#64707a;padding-right:10px'>Registered phone</td><td><b>{2}</b></td></tr>"
		       "<tr><td style='color:#64707a;padding-right:10px'>New phone</td><td><b>{3}</b></td></tr>"
		       "<tr><td style='color:#64707a;padding-right:10px'>When</td><td><b>{4}</b></td></tr></table>"
		       "<p>The attendance was NOT marked. Open the JEW HRMS app &gt; Admin &gt; <b>Phone approvals</b> to approve or reject this phone. "
		       "Approve only if the employee really changed his phone - someone else's phone or a cleared app also shows up here.</p>").format(
			esc(employee_doc.employee_name or ""), esc(employee_doc.name), esc(old_info or "-"), esc(new_info or "-"), now_datetime().strftime("%d-%m-%Y %H:%M"))
		frappe.sendmail(recipients=to, subject="New phone approval needed - {0} ({1})".format(employee_doc.employee_name or employee_doc.name, employee_doc.name),
		                message=msg, sender=_hrms_sender_email(), reference_doctype="Employee", reference_name=employee_doc.name)
	except Exception:
		frappe.log_error(title="JEW HRMS phone request mail failed", message=traceback.format_exc())


def _can_decide_phone(employee, user=None):
	u = user or frappe.session.user
	if _is_workflow_hr(u) or (_can_access_admin(u) and _in_hod_scope(employee, u)):
		return True
	try:
		return _is_dept_head_of(u, frappe.get_doc("Employee", employee))
	except Exception:
		return False


@frappe.whitelist()
def get_pending_phone_requests():
	_require_login()
	if not _phone_ready():
		return _ok({"requests": []})
	rows = frappe.get_all("Employee", filters={"status": "Active", "jew_phone_request_id": ["is", "set"]},
	                      fields=["name", "employee_name", "designation", "department", "jew_phone_info", "jew_phone_bound_on", "jew_phone_request_info", "jew_phone_request_on"],
	                      order_by="jew_phone_request_on desc", limit_page_length=0)
	out = [r for r in rows if r.get("jew_phone_request_on") and _can_decide_phone(r.name)]
	return _ok({"requests": out})


@frappe.whitelist()
def decide_phone_request(employee=None, decision=None, remarks=None):
	_require_login()
	if not employee or decision not in ("Approved", "Rejected") or not _phone_ready():
		return _fail("Employee and a valid decision are required.", "validation_error")
	if not _can_decide_phone(employee):
		return _fail("You do not have permission for this employee.", "permission_denied")
	row = frappe.db.get_value("Employee", employee, ["jew_phone_request_id", "jew_phone_request_info", "jew_phone_info"], as_dict=True) or {}
	if not row.get("jew_phone_request_id"):
		return _fail("There is no new phone waiting for approval.", "not_found")
	clear = {"jew_phone_request_id": None, "jew_phone_request_info": None, "jew_phone_request_on": None}
	if decision == "Approved":
		clear.update({"jew_phone_id": row.jew_phone_request_id, "jew_phone_info": row.jew_phone_request_info, "jew_phone_bound_on": now_datetime()})
	frappe.db.set_value("Employee", employee, clear, update_modified=False)
	frappe.get_doc("Employee", employee).add_comment("Info", "Attendance phone {0} by {1}: new phone {2} (was {3}).{4}".format(
		decision.lower(), _user_display_name(frappe.session.user), row.jew_phone_request_info or "-", row.jew_phone_info or "-", (" " + remarks) if remarks else ""))
	_safe_insert_notification(employee, "Attendance phone", "Your new phone was approved for attendance." if decision == "Approved"
	                          else "Your new phone was not approved. Please use your registered phone.", "Info", "Employee", employee)
	frappe.db.commit()
	return _ok({"employee": employee, "decision": decision}, "Phone approved." if decision == "Approved" else "Phone rejected.")


def bind_current_phones(days=30, dry_run=True):
	"""Go-live: bind every active employee who has no registered phone yet to the phone he punched from most in the last
	`days` days (Punch audit). Employees without punches are bound at their first punch."""
	if not _phone_ready():
		return {"error": "fields missing"}
	rows = frappe.db.sql("""select employee, device_id, max(device_model) model, max(os_version) os, max(browser) br, count(*) n, max(punch_time) last,
		sum(punch_time >= %s) n7 from `tabJEW Punch Audit` where punch_time >= %s and ifnull(device_id, '') != '' group by employee, device_id""",
		(add_days(today(), -7), add_days(today(), -days)), as_dict=True)
	best = {}
	for r in rows:
		# the phone used most in the last 7 days (someone who changed his phone recently keeps the new one), then in `days`, then the latest
		b = best.get(r.employee)
		if not b or (cint(r.n7), r.n, r.last) > (cint(b.n7), b.n, b.last):
			best[r.employee] = r
	done = 0
	for emp, r in best.items():
		if frappe.db.get_value("Employee", emp, "status") != "Active" or frappe.db.get_value("Employee", emp, "jew_phone_id"):
			continue
		info = " · ".join(x for x in (r.model, r.os, r.br) if x)[:140]
		if not dry_run:
			frappe.db.set_value("Employee", emp, {"jew_phone_id": r.device_id, "jew_phone_info": info, "jew_phone_bound_on": now_datetime()}, update_modified=False)
		done += 1
	if not dry_run:
		frappe.db.commit()
	return {"bound": done, "employees_with_phones": len(best)}


def _alert_dept_head(employee_doc, title, message):
	"""One app notification a day per employee + title to the employee's Dept Head (blocked punch tries). Best effort."""
	try:
		head = _employee_dept_head_email(employee_doc)
		if not head:
			return
		emp = frappe.db.get_value("Employee", {"user_id": head}, "name")
		if not emp:
			u = frappe.db.get_value("User", {"email": head}, "name")
			emp = frappe.db.get_value("Employee", {"user_id": u}, "name") if u else None
		if not emp or emp == employee_doc.name:
			return
		if frappe.db.sql("""select 1 from `tabJEW HRMS Notification` where employee = %s and title = %s and message like %s and creation >= %s limit 1""",
		                 (emp, title, "%({0})%".format(employee_doc.name), today())):
			return
		_safe_insert_notification(emp, title, message, "Warning", "Employee", employee_doc.name)
		frappe.db.commit()
	except Exception:
		frappe.log_error(title="JEW HRMS dept head alert failed", message=traceback.format_exc())


# ---- Fraud mail (10 Dec 2026) --------------------------------------------------------------------------------------------------
# Every caught bogus try (someone else's face, fake GPS, someone else's phone, blink-signal lock-out, a face far from the
# employee's usual, a face already registered on another employee) mails the employee's Dept Head AND HR, with the scan
# photo, at most once a day per employee and kind. Rules Center "audit.fraud_mail": All catches / Serious only / Off.
FRAUD_KINDS = {
	"other_face": "Someone else's face",
	"fake_gps": "Fake GPS location",
	"shared_phone": "Another employee's phone",
	"scan_lockout": "Live scan failed again and again (possible video / photo)",
	"face_unusual": "Face far from this employee's usual",
	"duplicate_face": "Face already registered on another employee",
	"face_fail": "Face did not match 3 times today",
}
FRAUD_SERIOUS = {"other_face", "fake_gps", "shared_phone", "duplicate_face"}
FACE_UNUSUAL_GAP = 0.15        # face match this much above the employee's own median = "face_unusual" mail (never blocks)
MIN_OUT_MINUTES = 30           # Rules Center "mark.min_out_minutes": Mark Out only this long after the Mark In
DUP_FACE_BLOCK = 0.35          # registration: another employee's face this close = refused (Rules Center "a.dup_face_block")
DUP_FACE_FLAG = 0.42           # registration: this close = allowed, Dept Head + HR mailed to check (Rules Center "a.dup_face_flag")


def _duplicate_face(employee, encoding):
	"""Registration: (other employee, distance, "block" / "flag") when this face is already registered for ANOTHER active
	employee, else None."""
	try:
		import numpy as np
		ids, matrix = _registered_face_matrix()
		if matrix is None or encoding is None:
			return None
		d = np.linalg.norm(matrix - np.array(encoding, dtype="float64"), axis=1)
		best, best_d = None, None
		for i in np.argsort(d):
			if ids[i] != employee:
				best, best_d = ids[i], float(d[i])
				break
		if best is None:
			return None
		if best_d < flt(_hr_rule("a.dup_face_block", DUP_FACE_BLOCK)):
			return best, round(best_d, 4), "block"
		if best_d < flt(_hr_rule("a.dup_face_flag", DUP_FACE_FLAG)):
			return best, round(best_d, 4), "flag"
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS duplicate face check failed")
	return None


def _duplicate_face_refusal(employee, encoding, photo=None):
	"""None = go on registering. A message (str) = refuse it. Mails the Dept Head + HR either way when the face is close."""
	dup = _duplicate_face(employee, encoding)
	if not dup:
		return None
	other, dist, action = dup
	other_name = frappe.db.get_value("Employee", other, "employee_name") or other
	try:
		emp_doc = frappe.get_doc("Employee", employee)
		_fraud_alert(emp_doc, "duplicate_face", "Face registration for this employee: the face is {0} to the registered face of {1} ({2}) - the same person "
		             "may be on two employee records, or one person is registering for another.".format(
		                 "almost identical" if action == "block" else "very close", other_name, other) + (" Registration REFUSED." if action == "block" else ""),
		             refused=(action == "block"), photo=photo, details={"Face distance": dist, "Registered by": frappe.session.user})
	except Exception:
		pass
	if action == "block":
		return "This face is already registered for {0}. One person can have only one employee face. Please contact HR.".format(other_name)
	return None


def _fraud_photo_bytes(image):
	"""base64 / data-URL JPEG -> bytes, else None."""
	try:
		import base64 as _b64
		text = str(image or "")
		if not text:
			return None
		if "," in text[:100]:
			text = text.split(",", 1)[1]
		return _b64.b64decode(text)
	except Exception:
		return None


def _fraud_alert(employee_doc, kind, what, refused=True, photo=None, details=None):
	"""Mail the employee's Dept Head + HR about a caught bogus try (with the scan photo). Never raises, never blocks."""
	try:
		mode = str(_hr_rule("audit.fraud_mail", "All catches", employee_doc.name) or "All catches")
		if mode == "Off" or (mode == "Serious only" and kind not in FRAUD_SERIOUS):
			return
		key = "jew_fraud_mail:{0}:{1}:{2}".format(employee_doc.name, kind, today())
		if frappe.cache().get_value(key):
			return
		frappe.cache().set_value(key, 1, expires_in_sec=26 * 3600)
		recipients = []
		head = _employee_dept_head_email(employee_doc)
		for em in ([head] if head else []) + list(_hr_emails() or []):
			if em and "@" in em and em.lower() not in [r.lower() for r in recipients]:
				recipients.append(em)
		if not recipients:
			return
		label = FRAUD_KINDS.get(kind, kind)
		emp = frappe.db.get_value("Employee", employee_doc.name, ["employee_name", "designation", "department", "custom_project", "branch"], as_dict=True) or {}
		project = frappe.db.get_value("Project", emp.get("custom_project"), "project_name") if emp.get("custom_project") else ""
		rows = [("Employee", "{0} ({1})".format(emp.get("employee_name") or employee_doc.name, employee_doc.name)),
		        ("Designation / project", " · ".join(x for x in (emp.get("designation"), project, emp.get("branch")) if x)),
		        ("When", now_datetime().strftime("%d-%m-%Y %H:%M")),
		        ("What happened", what),
		        ("Result", "Punch REFUSED" if refused else "Punch allowed - please check")]
		rows += [(k, v) for k, v in (details or {}).items() if v not in (None, "")]
		try:
			rows.append(("IP address", getattr(frappe.local, "request_ip", None) or ""))
		except Exception:
			pass
		table = "".join("<tr><td style='padding:4px 10px 4px 0;color:#64707a;vertical-align:top'>{0}</td><td style='padding:4px 0'><b>{1}</b></td></tr>".format(
			frappe.utils.escape_html(str(k)), frappe.utils.escape_html(str(v))) for k, v in rows if v not in (None, ""))
		message = ("<p><b>Attendance alert: {0}</b></p><table style='font-size:13px'>{1}</table>"
		           "<p style='color:#64707a;font-size:12px'>{2}This is an automatic message from JEW HRMS (Rules Center: audit.fraud_mail).</p>").format(
			frappe.utils.escape_html(label), table, "The photo taken during the scan is attached. " if photo else "")
		attachments = []
		data = _fraud_photo_bytes(photo) if photo else None
		if data:
			attachments.append({"fname": "scan_{0}.jpg".format(employee_doc.name), "fcontent": data})
		frappe.sendmail(recipients=recipients, subject="Attendance alert: {0} - {1} ({2})".format(label, emp.get("employee_name") or employee_doc.name, employee_doc.name),
		                message=message, sender=_hrms_sender_email(), attachments=attachments or None,
		                reference_doctype="Employee", reference_name=employee_doc.name)
		# own file (the site logger keeps ERROR only): sites/<site>/logs/jew_hrms_mobile.fraud_alerts.log - read by the weekly report
		frappe.logger("jew_hrms_mobile.fraud_alerts", allow_site=True).error(json.dumps(
			{"at": str(now_datetime()), "employee": employee_doc.name, "kind": kind, "refused": bool(refused), "what": what, "to": recipients}, default=str))
	except Exception:
		frappe.log_error(title="JEW HRMS fraud alert failed", message=traceback.format_exc())


def send_weekly_fraud_report(send=True, days=7):
	"""Every Monday (from the nightly process_missing_attendance): last week's caught tries and warning signs, mailed to HR.
	send=False only builds and returns the HTML (for a check)."""
	import os
	from collections import Counter, defaultdict
	end = getdate(today())
	start = add_days(end, -days)
	since = "{0} 00:00:00".format(start)
	names = {}

	def nm(e):
		if e not in names:
			names[e] = frappe.db.get_value("Employee", e, "employee_name") or e
		return "{0} ({1})".format(names[e], e)

	def section(title, rows, empty="None"):
		body = "".join("<li>{0}</li>".format(frappe.utils.escape_html(str(r))) for r in rows) if rows else "<li style='color:#64707a'>{0}</li>".format(empty)
		return "<h3 style='margin:18px 0 6px'>{0}</h3><ul style='margin:0;padding-left:18px'>{1}</ul>".format(frappe.utils.escape_html(title), body)

	parts = []
	# 1) mails sent for caught tries
	alerts = []
	path = frappe.get_site_path("logs", "jew_hrms_mobile.fraud_alerts.log")
	for p in (path, path + ".1"):
		if os.path.exists(p):
			with open(p, encoding="utf-8", errors="ignore") as fh:
				for line in fh:
					i = line.find("{")
					if i < 0:
						continue
					try:
						a = json.loads(line[i:])
					except Exception:
						continue
					if str(a.get("at", ""))[:10] >= str(start):
						alerts.append(a)
	by_kind = Counter(a.get("kind") for a in alerts)
	parts.append(section("Caught tries mailed to Dept Head + HR ({0})".format(len(alerts)),
	                     ["{0}: {1}".format(FRAUD_KINDS.get(k, k), n) for k, n in by_kind.most_common()]))
	parts.append(section("Who", ["{0} - {1}{2}".format(nm(a.get("employee")), FRAUD_KINDS.get(a.get("kind"), a.get("kind")), "" if a.get("refused") else " (allowed)")
	                             for a in alerts][:40]))
	# 2) warning signs in the punch data
	P = frappe.db.sql("""select employee, punch_time, log_type, device_id, face_distance from `tabJEW Punch Audit` where punch_time >= %s order by punch_time""", since, as_dict=True)
	dev = defaultdict(set)
	for p in P:
		if p.device_id:
			dev[p.device_id].add(p.employee)
	parts.append(section("One phone used by more than one employee", ["{0}: {1}".format(d, ", ".join(nm(e) for e in sorted(es))) for d, es in dev.items() if len(es) > 1]))
	day = defaultdict(list)
	for p in P:
		day[(p.employee, str(p.punch_time)[:10])].append(p)
	quick = []
	for (e, d), ps in day.items():
		ins = [p.punch_time for p in ps if p.log_type == "IN"]
		outs = [p.punch_time for p in ps if p.log_type == "OUT"]
		if ins and outs and 0 <= (min(outs) - min(ins)).total_seconds() <= 600:
			quick.append("{0} on {1}".format(nm(e), d))
	parts.append(section("Mark In and Mark Out within 10 minutes", quick[:30]))
	usual = {}
	for e, d in frappe.db.sql("""select employee, face_distance from `tabJEW Punch Audit` where face_distance > 0 and punch_time >= %s""", add_days(end, -45)):
		usual.setdefault(e, []).append(flt(d))
	odd = []
	for p in P:
		v = sorted(usual.get(p.employee) or [])
		if len(v) >= 8 and p.face_distance and flt(p.face_distance) > v[len(v) // 2] + FACE_UNUSUAL_GAP:
			odd.append("{0} on {1}: face match {2} (usual {3:.2f})".format(nm(p.employee), str(p.punch_time)[:16], p.face_distance, v[len(v) // 2]))
	parts.append(section("Face far from the employee's usual (please look at the photo in Punch audit)", odd[:30]))
	if frappe.db.has_column("Employee Checkin", "latitude"):
		pts = defaultdict(set)
		for r in frappe.db.sql("""select employee, date(time) d, round(latitude, 7) la, round(longitude, 7) lo from `tabEmployee Checkin`
			where time >= %s and latitude is not null and latitude != 0""", add_days(end, -30), as_dict=True):
			pts[(r.employee, r.la, r.lo)].add(str(r.d))
		rep = Counter(k[0] for k, v in pts.items() if len(v) >= 2 and max(v) >= str(start))
		parts.append(section("Exactly the same GPS point on different days (saved / fake location)", ["{0}: {1} point(s)".format(nm(e), n) for e, n in rep.most_common(20)]))
	man = frappe.db.sql("""select owner, count(*) from `tabEmployee Checkin` where time >= %s and ifnull(device_id, '') != 'JEW HRMS Mobile' group by owner order by 2 desc""", since)
	parts.append(section("Punches entered by hand (not from the app)", ["{0}: {1}".format(o, n) for o, n in man]))
	html = ("<p><b>Weekly attendance fraud report: {0} to {1}</b></p>{2}<p style='color:#64707a;font-size:12px;margin-top:18px'>"
	        "Automatic weekly report from JEW HRMS. Details and photos: Punch audit page.</p>").format(_fmt_dmy(start), _fmt_dmy(add_days(end, -1)), "".join(parts))
	if send:
		to = [e for e in (_hr_emails() or []) if e and "@" in e]
		if to:
			frappe.sendmail(recipients=to, subject="Weekly attendance fraud report: {0} to {1}".format(_fmt_dmy(start), _fmt_dmy(add_days(end, -1))),
			                message=html, sender=_hrms_sender_email())
	return html


def _checkin_datetime(timestamp=None):
	if not timestamp:
		return now_datetime()
	dt = get_datetime(timestamp)
	if getattr(dt, "tzinfo", None):
		dt = dt.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)
	return dt


def _bool(value):
	if isinstance(value, str):
		return value.strip().lower() in ("1", "true", "yes", "on")
	return bool(value)


def _parse_time(value, default=None):
	if value in (None, ""):
		return default
	if isinstance(value, time):
		return value
	if isinstance(value, timedelta):
		seconds = int(value.total_seconds())
		return time(seconds // 3600 % 24, seconds // 60 % 60, seconds % 60)
	if isinstance(value, datetime):
		return value.time().replace(microsecond=0)
	text = str(value).strip()
	for fmt in ("%H:%M:%S", "%H:%M"):
		try:
			return datetime.strptime(text, fmt).time()
		except ValueError:
			pass
	return default


def _minutes_between(start, end):
	if not start or not end:
		return 0
	start_dt = get_datetime(start)
	end_dt = get_datetime(end)
	if end_dt < start_dt:
		end_dt += timedelta(days=1)
	return round((end_dt - start_dt).total_seconds() / 60, 2)


def _set_if_has(doc, fieldname, value):
	if doc.meta.has_field(fieldname):
		doc.set(fieldname, value)


def _approval_field_exists(fieldname="jew_hrms_approval_status"):
	return frappe.get_meta("Leave Application").has_field(fieldname)


def _leave_approval_status(doc):
	if doc.meta.has_field("jew_hrms_approval_status") and doc.get("jew_hrms_approval_status"):
		return doc.get("jew_hrms_approval_status")
	if doc.status == "Approved":
		return APPROVAL_STATUSES["approved"]
	if doc.status == "Rejected":
		return APPROVAL_STATUSES["rejected"]
	if doc.status == "Cancelled":
		return APPROVAL_STATUSES["cancelled"]
	return APPROVAL_STATUSES["pending_hr"]


def _safe_insert_notification(employee=None, title=None, message=None, notification_type="Info", ref_doctype=None, ref_name=None):
	if not frappe.db.exists("DocType", "JEW HRMS Notification"):
		return None
	try:
		doc = frappe.new_doc("JEW HRMS Notification")
		doc.employee = employee
		doc.title = title or "JEW HRMS"
		doc.message = message or ""
		doc.notification_type = notification_type
		doc.reference_doctype = ref_doctype
		doc.reference_name = ref_name
		doc.is_read = 0
		doc.insert(ignore_permissions=True)
		return doc.name
	except Exception:
		frappe.log_error(traceback.format_exc(), "JEW HRMS notification failed")
		return None


def _month_range(date_value=None):
	base = getdate(date_value or today())
	start = base.replace(day=1)
	next_month = start.replace(year=start.year + (1 if start.month == 12 else 0), month=1 if start.month == 12 else start.month + 1)
	return start, add_days(next_month, -1)


# ---- Shift duty: staff on rotating 3 shifts (WTP pump / dosing operators) - 9 Dec 2026 ----------------------------------------
# HR Rules Center "mark.shift_work" (override per Employee / Project / Company) and "mark.night_out_hours". Everyone on
# "Normal (office timing)" - the default - gets 0 from _shift_pairs() and none of the shift-duty code below runs for them.
# Shift duty: a session is a Mark In and the next Mark Out, and belongs to the day of its Mark In - a night shift's Mark Out
# next morning closes the night's Mark In (up to night_out_hours after it). "2 IN/OUT a day" allows a second session on the
# same day. Office timing (late / early) is not checked; the day is judged by the hours of all its sessions added up.
SHIFT_WORK_NORMAL = "Normal (office timing)"
SHIFT_WORK_PAIRS = {"Shift duty - 1 IN/OUT a day": 1, "Shift duty - 2 IN/OUT a day": 2}
SHIFT_NIGHT_OUT_HOURS = 14
SHIFT_FULL_HOURS = 8   # 16 Dec 2026: Rules Center "mark.shift_full_hours" - hours of duty in the day that make it Present


def _shift_pairs(employee):
	"""Sessions (Mark In + Mark Out) allowed per day for a shift-duty employee; 0 = normal office staff."""
	if not employee:
		return 0
	try:
		return SHIFT_WORK_PAIRS.get(str(_hr_rule("mark.shift_work", SHIFT_WORK_NORMAL, employee) or "").strip(), 0)
	except Exception:
		return 0


def _night_out_hours(employee):
	return min(max(cint(_hr_rule("mark.night_out_hours", SHIFT_NIGHT_OUT_HOURS, employee)) or SHIFT_NIGHT_OUT_HOURS, 1), 20)


def _shift_full_hours(employee):
	"""Shift duty: hours of duty (all the day's shifts added up) that make the day Present - Rules Center "mark.shift_full_hours"."""
	try:
		v = flt(_hr_rule("mark.shift_full_hours", SHIFT_FULL_HOURS, employee))
	except Exception:
		v = 0
	return min(max(v or SHIFT_FULL_HOURS, 1), 24)


def _hm_label(minutes):
	minutes = max(0, int(minutes or 0))
	return "{0}h {1}m".format(minutes // 60, minutes % 60)


def _day_regularization_resolved(employee, day):
	"""HR already decided this day's Missing Mark regularization (same test as _today_regularization_resolved, any date)."""
	if not frappe.db.exists("DocType", "JEW Attendance Regularization"):
		return None
	return frappe.db.get_value("JEW Attendance Regularization", {
		"employee": employee, "attendance_date": getdate(day), "issue_type": ["in", MISSING_PUNCH_ISSUE_TYPES],
		"status": ["not in", ["Pending", "Cancelled"]]}, ["name", "status"], as_dict=True)


def _shift_state(employee, pairs=None):
	"""Shift duty, right now: the open Mark In (today's, or last night's within night_out_hours), how many sessions were
	started today, and the next punch (IN / OUT / None = all of today's sessions are done)."""
	pairs = pairs or _shift_pairs(employee) or 1
	now = now_datetime()
	today_d = getdate(now)
	window = timedelta(hours=_night_out_hours(employee))
	since = min(datetime.combine(today_d, time.min), now - window)
	rows = frappe.get_all("Employee Checkin", filters=[["employee", "=", employee], ["time", ">=", since], ["time", "<=", now]],
	                      fields=["name", "log_type", "time"], order_by="time asc")
	open_in = None
	if rows and rows[-1].log_type == "IN":
		t = get_datetime(rows[-1].time)
		if getdate(t) == today_d or (now - t <= window and not _day_regularization_resolved(employee, getdate(t))):
			open_in = t
	ins_today = sum(1 for r in rows if r.log_type == "IN" and getdate(r.time) == today_d)
	nxt = "OUT" if open_in else ("IN" if ins_today < pairs else None)
	return {"pairs": pairs, "open_in": open_in, "ins_today": ins_today, "next": nxt}


def _shift_day_summary(employee, day):
	"""Shift duty: the sessions (Mark In -> next Mark Out) that STARTED on `day`; a night shift's Mark Out may fall on the
	next morning (within night_out_hours). -> {sessions, minutes, first_in, last_out, open_in}"""
	day = getdate(day)
	window = timedelta(hours=_night_out_hours(employee))
	start = datetime.combine(day, time.min)
	rows = frappe.get_all("Employee Checkin", filters=[["employee", "=", employee], ["time", ">=", start], ["time", "<", start + timedelta(days=1) + window]],
	                      fields=["log_type", "time"], order_by="time asc")
	sessions, cur = [], None
	for r in rows:
		t = get_datetime(r.time)
		if r.log_type == "IN":
			if getdate(t) != day:
				break   # the next day's first session - not this day's
			cur = t
		elif r.log_type == "OUT" and cur:
			if getdate(t) == day or t - cur <= window:
				sessions.append((cur, t))
			cur = None
	minutes = sum(int((b.replace(second=0, microsecond=0) - a.replace(second=0, microsecond=0)).total_seconds() // 60) for a, b in sessions)
	return {"sessions": sessions, "minutes": max(0, minutes), "first_in": sessions[0][0] if sessions else cur,
	        "last_out": sessions[-1][1] if sessions else None, "open_in": cur}


def _shift_sequence(employee, requested, pairs):
	st = _shift_state(employee, pairs)
	nxt = st["next"]
	if requested and requested != nxt:
		if requested == "IN":
			if st["open_in"]:
				return None, "already_marked_in", "Please mark out of your current shift first."
			return None, "already_marked_out", "All shifts for today are already marked."
		return None, "mark_in_required", "Please mark in before marking out."
	if nxt:
		return nxt, None, None
	return None, "already_marked_out", "All shifts for today are already marked."


def _shift_policy_result(employee, policy, attendance_date):
	"""Shift duty: no office-timing (late / early) checks. Hours = all sessions that started on the day, added up - no break is
	taken off, a shift is all duty (16 Dec 2026); full day = Rules Center "mark.shift_full_hours" (8) less the policy's logout
	grace -> Present, never Half Day / Absent; Half Day from the policy's Half Day Minimum Hours; less -> HR (Short Hours)."""
	s = _shift_day_summary(employee, attendance_date)
	hours = round(max(0, s["minutes"]) / 60.0, 2) if s["sessions"] else 0.0
	full = _shift_full_hours(employee)
	half = min(flt(policy.half_day_minimum_hours or 4), full)
	full_ok = bool(s["sessions"]) and hours >= full - int(policy.get("attendance_logout_grace_minute") or 0) / 60.0
	issues = []
	if s["open_in"] and not s["sessions"]:
		issues.append({"issue_type": "Missing Mark Out", "count": 1, "limit": 0, "action": "Regularization Required"})
	elif s["sessions"] and not full_ok:
		count = _issue_count(employee, "Short Hours", attendance_date) + 1
		limit = int(policy.max_short_hours_allowed_per_month or 0)
		action = policy.action_after_short_hours_limit or "Regularization Required"
		issues.append({"issue_type": "Short Hours", "count": count, "limit": limit, "action": action if not limit or count > limit else "Warn Only",
		               "working_hours": hours, "attendance_status": "Half Day / Short Hours" if hours >= half else "Absent / HR Review"})
	blocked = any(i.get("action") == "Block Attendance" for i in issues)
	return {"ok": not blocked, "policy": _policy_payload(policy), "issues": issues, "status": "Present" if not issues else "Regularization Pending",
	        "working_hours": hours, "within_grace_window": full_ok, "shift_duty": True, "half_ok": bool(s["sessions"]) and hours >= half,
	        "sessions": len(s["sessions"]), "od_half": "", "od_office_ok": False, "od_time": None, "od_full_cover": False}


def _shift_update_attendance(employee, day, summary, policy_result):
	"""Shift duty: a later session of the day updates the Attendance the first one created - times, hours, and a Half Day that
	is now a full day. Only an app-made Present / Half Day is touched (never leave, a manual change or an HR decision)."""
	fields = ["name", "status", "leave_type"] + (["jew_manual_by"] if frappe.db.has_column("Attendance", "jew_manual_by") else [])
	att = frappe.db.get_value("Attendance", {"employee": employee, "attendance_date": getdate(day), "docstatus": 1}, fields, as_dict=True)
	if not att or att.status not in ("Present", "Half Day") or att.get("leave_type") or att.get("jew_manual_by"):
		return None
	upd = {"working_hours": policy_result.get("working_hours") or 0}
	if summary.get("first_in"):
		upd["in_time"] = summary["first_in"]
	if summary.get("last_out"):
		upd["out_time"] = summary["last_out"]
	status = _attendance_status_from_policy(policy_result)[0]
	hr_decided = frappe.db.exists("JEW Attendance Regularization", {"employee": employee, "attendance_date": getdate(day),
	                              "status": ["in", ["Marked Half Day", "Marked LWP", "Rejected"]]})
	if att.status == "Half Day" and status == "Present" and not hr_decided:
		upd.update({"status": "Present", "half_day_status": None})
	frappe.db.set_value("Attendance", att.name, upd)
	if upd.get("status"):
		frappe.get_doc("Attendance", att.name).add_comment("Info", "Shift duty: the shifts of the day add up to a full day - status changed from Half Day to Present.")
	return {"attendance": att.name, "status": upd.get("status") or att.status, "updated": True}


def _shift_after_out(employee, out_doc, context=None):
	"""Shift duty, after a Mark Out: judge the day the closed session started on (a night shift's Mark Out next morning belongs
	to the night before) by the hours of all its sessions, raise or settle its Short Hours record, then create or update that
	day's Attendance."""
	out_t = get_datetime(out_doc.time)
	last_in = frappe.db.sql("select time from `tabEmployee Checkin` where employee = %s and log_type = 'IN' and time < %s order by time desc limit 1",
	                        (employee.name, out_t))
	day = getdate(last_in[0][0]) if last_in else getdate(out_t)
	shift = employee.get("default_shift")
	summary = _shift_day_summary(employee.name, day)
	pr = _evaluate_attendance_policy(employee.name, day, summary["first_in"], summary["last_out"], shift)
	short = next((i for i in pr.get("issues", []) if i.get("issue_type") == "Short Hours"), None)
	if short and short.get("action") != "Warn Only":
		_create_regularization(employee.name, day, "Short Hours", summary["first_in"], summary["last_out"], pr.get("working_hours"),
		                       short.get("action"), linked_employee_checkin=out_doc.name)
	elif not short and pr.get("shift_duty") and frappe.db.exists("DocType", "JEW Attendance Regularization"):
		# a later shift completed the day's hours: its own still-pending Short Hours record is settled
		for name in frappe.get_all("JEW Attendance Regularization", filters={"employee": employee.name, "attendance_date": day,
		                                                                     "issue_type": "Short Hours", "status": "Pending"}, pluck="name"):
			frappe.db.set_value("JEW Attendance Regularization", name, {"status": "Approved as Present", "approved_by": "Administrator",
			                    "remarks": "Auto-resolved: full hours completed (shift duty)."}, update_modified=False)
	att = _ensure_attendance(employee.name, day, summary["first_in"], summary["last_out"], pr, shift)
	if att.get("skipped") == "already_exists" and pr.get("shift_duty"):
		att = _shift_update_attendance(employee.name, day, summary, pr) or att
	if context is not None:
		context.update({"shift_day": str(day), "shift_hours": pr.get("working_hours"), "attendance_result": att})
	return pr


def _attendance_sequence(employee, requested=None):
	requested = (requested or "").upper().strip()
	if requested and requested not in ("IN", "OUT"):
		return None, "validation_error", "Invalid attendance type."
	resolved = _today_regularization_resolved(employee)
	if resolved:
		return None, "already_resolved", "Today's attendance was already resolved by HR ({0}).".format(resolved.status)
	shift_pairs = _shift_pairs(employee)
	if shift_pairs:
		return _shift_sequence(employee, requested, shift_pairs)
	rows = _today_checkins(employee)
	has_in = any(row.log_type == "IN" for row in rows)
	has_out = any(row.log_type == "OUT" for row in rows)
	if requested:
		if requested == "IN" and has_in:
			return None, "already_marked_in", "Mark In is already completed for today."
		if requested == "OUT" and not has_in:
			return None, "mark_in_required", "Please mark in before marking out."
		if requested == "OUT" and has_out:
			return None, "already_marked_out", "Mark Out is already completed for today."
		return requested, None, None
	if not has_in:
		return "IN", None, None
	if not has_out:
		return "OUT", None, None
	return None, "already_marked_out", "Attendance is already completed for today."


# Issue types whose resolution FABRICATES a check-in/check-out that never really
# happened (Missing Mark ...) - only these should stop the app from offering a
# real Check In/Check Out for today (see _today_regularization_resolved below).
# Late Coming / Early Going / Late Arrival / the self-service "Late Coming
# Check-in" / "Early Going Check-out" types are the OPPOSITE case: they only
# ever get raised or auto-applied AFTER a real check-in already happened today
# (that real punch is how the lateness was detected in the first place), so an
# employee who is auto-marked Half Day for arriving late this morning must
# still be able to check out normally this evening - resolving one of these
# never means "the day is finalized, stop offering Check In/Check Out".
MISSING_PUNCH_ISSUE_TYPES = ("Missing Mark Out", "Missing Mark In & Out", "Missing Mark In (Half Day)", "Missing Mark Out (Half Day)")


def _today_regularization_resolved(employee):
	"""If HR has already decided TODAY's Missing-Mark regularization for this
	employee (any outcome except still-Pending or Cancelled), the day is
	finalized - the app should stop offering Check In/Check Out for it, rather
	than letting the employee mark a fresh, later check-in that a
	resolved-but-empty "Missing Mark In" day would otherwise still show
	(can_mark_in only looks at whether an Employee Checkin row exists yet, not
	whether HR already settled the day). Scoped to MISSING_PUNCH_ISSUE_TYPES
	only - see the constant's comment for why Late Coming/Early Going/Late
	Arrival must never trigger this."""
	if not frappe.db.exists("DocType", "JEW Attendance Regularization"):
		return None
	return frappe.db.get_value(
		"JEW Attendance Regularization",
		{
			"employee": employee, "attendance_date": today(),
			"issue_type": ["in", MISSING_PUNCH_ISSUE_TYPES],
			"status": ["not in", ["Pending", "Cancelled"]],
		},
		["name", "status"], as_dict=True,
	)


def _attendance_status_payload(employee):
	checkins = _today_checkins(employee.name)
	checkin = next((row.time for row in checkins if row.log_type == "IN"), None)
	checkout = next((row.time for row in reversed(checkins) if row.log_type == "OUT"), None)
	checkin_label = get_datetime(checkin).strftime("%H:%M") if checkin else None
	checkout_label = get_datetime(checkout).strftime("%H:%M") if checkout else None
	face = _active_face(employee.name)
	locations = _assigned_locations(employee.name)
	completed = bool(checkin and checkout)
	loc_optional = _location_optional(employee.name)
	location_state = "optional" if loc_optional else ("not_assigned" if not locations else "unknown")
	regularization = _today_regularization_resolved(employee.name)
	can_mark_in = bool(face and (locations or loc_optional) and not checkin)
	can_mark_out = bool(face and (locations or loc_optional) and checkin and not checkout)
	status = "completed" if completed else ("in" if checkin else "not_marked")
	status_label = "Attendance completed" if completed else (f"Marked In at {checkin_label}" if checkin_label else "Not marked today")
	shift_extra = {}
	shift_pairs = _shift_pairs(employee.name)
	if shift_pairs:
		# shift duty (Rules Center "mark.shift_work"): up to 2 sessions a day, a night shift is marked out next morning.
		# "shift_done" = a session is finished and the next one can still be marked in today.
		st = _shift_state(employee.name, shift_pairs)
		summ = _shift_day_summary(employee.name, today())
		ready = bool(face and (locations or loc_optional))
		can_mark_in, can_mark_out = ready and st["next"] == "IN", ready and st["next"] == "OUT"
		if st["open_in"]:
			checkin, checkout = st["open_in"], None
			status = "in"
			status_label = ("Marked In at {0}" if getdate(checkin) == getdate(today()) else "Marked In yesterday at {0}").format(checkin.strftime("%H:%M"))
		elif st["ins_today"] and summ["sessions"]:
			checkin, checkout = summ["first_in"], summ["last_out"]
			status = "completed" if st["next"] is None else "shift_done"
			status_label = "Attendance completed" if st["next"] is None else "Shift done. You can mark in again for the next shift."
		else:
			checkin, checkout = None, None
			status, status_label = "not_marked", "Not marked today"
		checkin_label = get_datetime(checkin).strftime("%H:%M") if checkin else None
		checkout_label = get_datetime(checkout).strftime("%H:%M") if checkout else None
		shift_extra = {"shift_duty": True, "shift_pairs": shift_pairs, "shifts_today": len(summ["sessions"]),
		               "working_hours": _hm_label(summ["minutes"]) if summ["minutes"] else None}
	if regularization:
		can_mark_in = False
		can_mark_out = False
		status = "regularized"
		status_label = "Today's attendance was already resolved by HR ({0})".format(regularization.status)
	return {
		"employee": employee.name,
		"employee_id": employee.name,
		"employee_name": employee.employee_name or employee.name,
		"date": today(),
		"checkins": checkins,
		"checkin": checkin,
		"checkout": checkout,
		"in_time": checkin,
		"out_time": checkout,
		"status": status,
		"status_label": status_label,
		"can_mark_in": can_mark_in,
		"can_mark_out": can_mark_out,
		"face_registered": bool(face),
		"location_assigned": bool(locations) or loc_optional,
		"location_optional": loc_optional,
		"location_status": location_state,
		"face_status": {"registered": bool(face), "last_updated_on": face.last_updated_on if face else None, **_face_approval.status_extra(employee.name)},
		"location_details": {"assigned": len(locations), "ready": bool(locations) or loc_optional, "optional": loc_optional, "status": location_state},
		# what the app says when no location is assigned: the employee's Dept Head by name (else "admin")
		"location_help": None if (locations or loc_optional) else _location_missing_message(employee.name),
		"in_time_label": checkin_label,
		"out_time_label": checkout_label,
		# the app films the live scan (turn head / blink) before Mark In / Out when this is true
		"live_scan": _live_scan_for(employee.name),
		# 7 Dec 2026 trial: the app's "smart blink" scan for the employees listed in site_config (see liveness_active.smart_for)
		"live_scan_smart": _live_scan_smart_for(employee.name),
		# 24 Dec 2026: the app offers the phone's back camera (Rules Center, per employee)
		"back_camera": bool(cint(_hr_rule("mark.back_camera", 0, employee.name))),
		**shift_extra,
	}


def _location_missing_message(employee_name):
	"""'Location not assigned' naming who can fix it: the employee's Dept Head (Dept Head Email -> user's name), who can
	assign locations to their team from the app (Locations / geofence). Falls back to "admin"."""
	try:
		head = frappe.db.get_value("Employee", employee_name, "custom_dept_head_email") if frappe.db.has_column("Employee", "custom_dept_head_email") else None
		head = (head or "").strip()
		name = (frappe.db.get_value("User", {"name": head}, "full_name") or frappe.db.get_value("User", {"email": head}, "full_name")) if head else None
		if name and name.strip():
			return "Location not assigned. Please contact your Dept Head ({0}).".format(" ".join(name.split()))
	except Exception:
		pass
	return "Location not assigned. Please contact admin."


def _live_scan_for(employee_name):
	try:
		from jew_hrms_mobile import liveness_service
		return bool(liveness_service.active_for(employee_name))
	except Exception:
		return False


def _live_scan_smart_for(employee_name):
	try:
		from jew_hrms_mobile import liveness_active
		return bool(liveness_active.smart_for(employee_name))
	except Exception:
		return False


def _get_active_policy(employee=None, shift=None, required=False):
	if not frappe.db.exists("DocType", "JEW Shift Attendance Policy"):
		if required:
			frappe.throw(_("Shift policy is not configured. Please contact HR/Admin."))
		return None
	filters = {"is_active": 1}
	if shift:
		name = frappe.db.get_value("JEW Shift Attendance Policy", {**filters, "shift_name": shift}, "name")
		if name:
			return frappe.get_doc("JEW Shift Attendance Policy", name)
	name = frappe.db.get_value("JEW Shift Attendance Policy", filters, "name", order_by="modified desc")
	if name:
		return frappe.get_doc("JEW Shift Attendance Policy", name)
	if required:
		frappe.throw(_("Shift policy is not configured. Please contact HR/Admin."))
	return None


def _policy_payload(doc):
	if not doc:
		return None
	fields = [
		"name",
		"shift_name",
		"shift_start_time",
		"shift_end_time",
		"break_minutes",
		"full_day_minimum_hours",
		"half_day_minimum_hours",
		"late_coming_grace_minutes",
		"early_going_grace_minutes",
		"attendance_login_grace_minute",
		"attendance_logout_grace_minute",
		"max_late_coming_allowed_per_month",
		"max_early_going_allowed_per_month",
		"max_short_hours_allowed_per_month",
		"action_after_late_limit",
		"action_after_early_limit",
		"action_after_short_hours_limit",
		"is_active",
	]
	return {field: doc.get(field) for field in fields}


def _issue_count(employee, issue_type, date_value=None):
	if not frappe.db.exists("DocType", "JEW Attendance Regularization"):
		return 0
	start, end = _month_range(date_value)
	return frappe.db.count(
		"JEW Attendance Regularization",
		{"employee": employee, "issue_type": issue_type, "attendance_date": ["between", [start, end]], "status": ["!=", "Rejected"]},
	)


def _get_festival_exemption(attendance_date):
	"""Active JEW Festival Exemption record for this date, if any (HR-managed via
	Desk - see JEW Festival Exemption). None of the normal Early Going grace/
	monthly-count machinery applies on an exempt date; see _evaluate_attendance_policy."""
	if not frappe.db.exists("DocType", "JEW Festival Exemption"):
		return None
	name = frappe.db.get_value("JEW Festival Exemption", {"exemption_date": attendance_date, "is_active": 1}, "name")
	return frappe.get_doc("JEW Festival Exemption", name) if name else None


def _festival_cutoff_time(festival, employee):
	"""IT department gets its own (earlier) allowed time if one is configured;
	everyone else uses the festival's default allowed time."""
	dept = str(frappe.db.get_value("Employee", employee, "department") or "")
	is_it = dept.split(" - ")[0].strip().upper() == "IT"
	if is_it and festival.get("it_department_allowed_time"):
		return _parse_time(festival.it_department_allowed_time, time(17, 0))
	return _parse_time(festival.default_allowed_time, time(17, 0))


# Half-day On Duty + office for the other half: an APPROVED half-day Attendance Request (custom_half_day_type = which half is On Duty)
# means the employee is out on duty for one half. If they are ALSO in the office for the other half (IN and OUT punched at least
# this many hours apart) the day is Present - HRMS alone would leave it a Half Day with the other half Absent. The late rule is
# waived for a first-half duty (they arrive at midday by design), the early-going rule for a second-half duty.
OD_HALF_OFFICE_MIN_HOURS = 2.0


def _approved_od_half_request(employee, attendance_date):
	"""(request name, 'First Half' | 'Second Half' | '') of the approved half-day On Duty / WFH request on this date, else None."""
	fields = ["name"] + (["custom_half_day_type"] if frappe.get_meta("Attendance Request").has_field("custom_half_day_type") else [])
	rows = frappe.get_all("Attendance Request", filters={"employee": employee, "docstatus": 1, "half_day": 1, "half_day_date": getdate(attendance_date)},
	                      fields=fields, limit_page_length=1)
	if not rows:
		return None
	return rows[0].name, (rows[0].get("custom_half_day_type") or "")


def _office_span_hours(in_dt, out_dt):
	if not (in_dt and out_dt):
		return 0.0
	return max(0.0, (get_datetime(out_dt) - get_datetime(in_dt)).total_seconds() / 3600.0)


def _finalize_od_half_present(employee, attendance_date, in_time=None, out_time=None, policy_result=None):
	"""Half-day On Duty approved + the employee was in the office for the other half -> Present. Only ever upgrades the Half Day
	that this very On Duty request created or changed (HRMS marks it Half Day with the other half Absent without looking at the
	punches); never touches any other attendance. Best-effort, callers wrap it in try/except."""
	attendance_date = getdate(attendance_date)
	req = _approved_od_half_request(employee, attendance_date)
	if not req:
		return None
	att = frappe.db.get_value("Attendance", {"employee": employee, "attendance_date": attendance_date, "docstatus": 1, "status": "Half Day"},
	                          ["name", "attendance_request", "leave_type", "leave_application"], as_dict=True)
	if not att or (att.attendance_request and att.attendance_request != req[0]):
		return None
	if att.leave_application or att.leave_type:
		return None   # 15 Dec 2026: a half-day LEAVE stays Half Day - a duty for the other half never cancels the leave half
	if not (in_time and out_time):
		p = frappe.db.sql("select min(case when log_type = 'IN' then time end), max(case when log_type = 'OUT' then time end) "
		                  "from `tabEmployee Checkin` where employee = %s and date(time) = %s", (employee, attendance_date))
		in_time, out_time = (p[0][0], p[0][1]) if p else (None, None)
	span = _office_span_hours(in_time, out_time)
	if span < flt(_hr_rule("mark.od_office", OD_HALF_OFFICE_MIN_HOURS)):
		return None
	frappe.db.set_value("Attendance", att.name, {"status": "Present", "half_day_status": None, "late_entry": 0, "early_exit": 0, "attendance_request": req[0],
	                                             "in_time": get_datetime(in_time), "out_time": get_datetime(out_time), "working_hours": round(span, 2)})
	frappe.get_doc("Attendance", att.name).add_comment("Info", "Half-day On Duty ({0}) + office for the other half: status changed from Half Day to Present.".format(req[1] or "half day"))
	# the late / early / short-hours records of this very day no longer count towards the monthly limits (HR-approved ones are left alone)
	if frappe.db.exists("DocType", "JEW Attendance Regularization"):
		waive = ["Short Hours"] + (["Late Coming", "Late Arrival"] if req[1] == "First Half" else ["Early Going"] if req[1] == "Second Half" else [])
		for r in frappe.get_all("JEW Attendance Regularization", filters={"employee": employee, "attendance_date": attendance_date, "issue_type": ["in", waive],
		                                                                  "status": ["in", ["Pending", "Marked Late Coming", "Marked Half Day", "Marked Early Going"]]}, fields=["name", "remarks"]):
			frappe.db.set_value("JEW Attendance Regularization", r.name, {"status": "Rejected", "remarks": ((r.remarks or "") + " [Waived: half-day On Duty + office]").strip()}, update_modified=False)
	return att.name


def _parse_od_clock(value):
	"""'9:00 AM' / '09:00' / '14:30:00' -> datetime.time, else None."""
	text = str(value or "").strip().upper().replace(".", "")
	for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M:%S", "%H:%M"):
		try:
			return datetime.strptime(text, fmt).time()
		except ValueError:
			pass
	return None


def _od_time_from_text(explanation):
	"""The window request_on_duty folds into the explanation as "(Time: 10:00 AM to 12:00 PM)" -> (from time, to time), else None."""
	m = __import__("re").search(r"[(]Time:[ ]*(.+?)[ ]+to[ ]+(.+?)[)][ ]*$", str(explanation or ""))
	if not m:
		return None
	a, b = _parse_od_clock(m.group(1)), _parse_od_clock(m.group(2))
	return (a, b) if a and b and a < b else None


def _approved_od_time_window(employee, attendance_date):
	"""(request name, from time, to time) of an APPROVED full-day-type "Particular Time" On Duty request covering this date, else None.
	The time window is the one already stored in the request's explanation text - no extra fields."""
	d = getdate(attendance_date)
	for r in frappe.get_all("Attendance Request", filters={"employee": employee, "docstatus": 1, "half_day": 0, "from_date": ["<=", d], "to_date": [">=", d]},
	                        fields=["name", "explanation"]):
		w = _od_time_from_text(r.explanation)
		if w:
			return r.name, w[0], w[1]
	return None


_WAIVABLE_ISSUES = ("Late Coming", "Late Arrival", "Early Going", "Short Hours")


def _apply_time_od_attendance(doc):
	"""A "Particular Time" On Duty request was just approved: HRMS made EVERY day of it Present. Each day is put right here, because the
	duty hours only count as time worked (see _evaluate_attendance_policy):
	  - the duty window covers the whole shift  -> stays Present (a whole-day duty)
	  - IN and OUT punched                      -> status from the policy (Present / Half Day); late / early / short-hours records that no longer apply are waived
	  - otherwise (no punches yet / no OUT)     -> the Present HRMS just made is cancelled; the normal flow decides when the employee punches (nightly job marks Absent if never)
	Best-effort; the caller wraps it in try/except."""
	emp = doc.employee
	shift = frappe.db.get_value("Employee", emp, "default_shift")
	for i in range(date_diff(doc.to_date, doc.from_date) + 1):
		d = getdate(add_days(doc.from_date, i))
		att = frappe.db.get_value("Attendance", {"employee": emp, "attendance_date": d, "docstatus": 1, "attendance_request": doc.name}, ["name", "status"], as_dict=True)
		if not att:
			continue
		p = frappe.db.sql("select min(case when log_type = 'IN' then time end), max(case when log_type = 'OUT' then time end) from `tabEmployee Checkin` "
		                  "where employee = %s and date(time) = %s", (emp, d))
		in_t, out_t = (p[0][0], p[0][1]) if p else (None, None)
		pr = _evaluate_attendance_policy(emp, d, in_t, out_t, shift)
		if pr.get("od_full_cover"):
			continue
		if in_t and out_t:
			status, le, ee = _attendance_status_from_policy(pr)
			if not status:
				continue
			frappe.db.set_value("Attendance", att.name, {"status": status, "half_day_status": "Absent" if status == "Half Day" else None, "late_entry": le, "early_exit": ee,
			                                             "in_time": get_datetime(in_t), "out_time": get_datetime(out_t), "working_hours": pr.get("working_hours") or 0})
			frappe.get_doc("Attendance", att.name).add_comment("Info", "Particular-time On Duty: duty hours + office punches evaluated by the shift policy -> {0}.".format(status))
			if frappe.db.exists("DocType", "JEW Attendance Regularization"):
				still = {i.get("issue_type") for i in (pr.get("issues") or [])}
				waive = [t for t in _WAIVABLE_ISSUES if t not in still]
				for r in frappe.get_all("JEW Attendance Regularization", filters={"employee": emp, "attendance_date": d, "issue_type": ["in", waive],
				                                                                  "status": ["in", ["Pending", "Marked Late Coming", "Marked Half Day", "Marked Early Going"]]}, fields=["name", "remarks"]):
					frappe.db.set_value("JEW Attendance Regularization", r.name, {"status": "Rejected", "remarks": ((r.remarks or "") + " [Waived: particular-time On Duty]").strip()}, update_modified=False)
		else:
			frappe.get_doc("Attendance", att.name).cancel()


# NP2 "relaxation" rule. site_config "jew_np2_relax" = {"projects": ["PROJ-0004"], "allow": 4, "minutes": 60}. Without that key (or for an
# employee of another project) nothing changes. For such an employee, IN up to `minutes` after shift start (after the normal late-mark grace)
# and OUT up to `minutes` before shift end (before the normal early grace) each use one of `allow` relaxations a month, late + early counted
# together; the (allow+1)th use is a Half Day. Later than `minutes` late / earlier than `minutes` early is a Half Day straight away.
def _relax_cfg(employee):
	conf = frappe.conf.get("jew_np2_relax")
	if not conf or not isinstance(conf, dict):
		return None
	proj = frappe.db.get_value("Employee", employee, "custom_project")
	if not proj or proj not in (conf.get("projects") or []):
		return None
	return {"allow": cint(conf.get("allow") or 4), "minutes": cint(conf.get("minutes") or 60), "free_early": cint(conf.get("free_early") or 15), "since": conf.get("since")}


def _relax_prior_uses(employee, attendance_date, start_t, end_t, cfg, free_late, break_minutes, full_hours):
	"""How many relaxations this employee already used earlier this month (days before attendance_date), from the real punches."""
	first = attendance_date.replace(day=1)
	if cfg.get("since"):                 # optional "since": count only from this date (a fresh start part-way through a month)
		first = max(first, getdate(cfg["since"]))
	if first >= attendance_date:
		return 0
	rows = frappe.db.sql("select date(time), min(case when log_type = 'IN' then time end), max(case when log_type = 'OUT' then time end) "
	                     "from `tabEmployee Checkin` where employee = %s and time >= %s and time < %s group by date(time)", (employee, first, attendance_date))
	apps = frappe.get_all("JEW Late Early Application", filters={"employee": employee, "status": "Approved", "application_date": ["between", [first, add_days(attendance_date, -1)]]},
	                      fields=["application_date", "application_type"]) if frappe.db.exists("DocType", "JEW Late Early Application") else []
	ok_late = {getdate(a.application_date) for a in apps if a.application_type == "Late Coming"}
	ok_early = {getdate(a.application_date) for a in apps if a.application_type == "Early Going"}
	span, free_e = timedelta(minutes=cfg["minutes"]), timedelta(minutes=cfg["free_early"])
	uses = 0
	for d, t_in, t_out in rows:
		d = getdate(d)
		s_dt, e_dt = datetime.combine(d, start_t), datetime.combine(d, end_t)
		if t_in and s_dt + timedelta(minutes=free_late) < t_in <= s_dt + span and d not in ok_late:
			uses += 1
		if t_out:
			done = bool(t_in) and (((t_out - t_in).total_seconds() / 60.0 - break_minutes) / 60.0) >= full_hours
			if e_dt - span <= t_out < e_dt - free_e and not done and d not in ok_early:
				uses += 1
	return uses


def _evaluate_attendance_policy(employee, attendance_date=None, in_time=None, out_time=None, shift=None):
	policy = _get_active_policy(employee=employee, shift=shift)
	if not policy:
		return {"ok": False, "message": "Shift policy is not configured. Please contact HR/Admin.", "issues": [], "status": "Shift Policy Missing"}
	attendance_date = getdate(attendance_date or today())
	if _shift_pairs(employee):
		return _shift_policy_result(employee, policy, attendance_date)   # shift duty: hours of the day's sessions, no office timing
	issues = []
	policy_shift_start = _parse_time(policy.shift_start_time, time(9, 30))
	policy_shift_end = _parse_time(policy.shift_end_time, time(18, 30))
	# Particular-time On Duty (approved): a window at the start of the shift moves the effective start to the end of the window, a window at the end
	# moves the effective end to its start, a window covering the whole shift is a whole-day duty; the duty hours always count as time worked.
	od_time_adj, od_hours, od_full_cover = None, 0.0, False
	try:
		od_tw = _approved_od_time_window(employee, attendance_date)
	except Exception:
		od_tw = None
	if od_tw:
		lg, og = int(policy.get("attendance_login_grace_minute") or 0), int(policy.get("attendance_logout_grace_minute") or 0)
		s_dt, e_dt = datetime.combine(attendance_date, policy_shift_start), datetime.combine(attendance_date, policy_shift_end)
		w1, w2 = datetime.combine(attendance_date, od_tw[1]), datetime.combine(attendance_date, od_tw[2])
		od_hours = max(0.0, (min(w2, e_dt) - max(w1, s_dt)).total_seconds() / 3600.0)
		morning = w1 <= s_dt + timedelta(minutes=lg) and w2 > s_dt
		evening = w2 >= e_dt - timedelta(minutes=og) and w1 < e_dt
		if morning and evening:
			od_full_cover = True
		elif morning:
			policy_shift_start = min(w2, e_dt).time()
		elif evening:
			policy_shift_end = max(w1, s_dt).time()
		od_time_adj = {"from": od_tw[1].strftime("%H:%M"), "to": od_tw[2].strftime("%H:%M")}
	in_dt = get_datetime(in_time) if in_time else None
	out_dt = get_datetime(out_time) if out_time else None
	working_hours = 0
	if in_dt and out_dt:
		working_minutes = _minutes_between(in_dt, out_dt) - int(policy.break_minutes or 0)
		working_hours = max(0, round(working_minutes / 60, 2))
	if od_hours and in_dt and out_dt:
		working_hours = round(working_hours + od_hours, 2)
	full_day_minimum_hours = float(policy.full_day_minimum_hours or 8)
	np26 = _np26_on() and (policy.get("shift_name") == NP26_POLICY_SHIFT)
	relax, relax_prior, relax_late_used = _relax_cfg(employee), 0, False
	if relax:
		try:
			relax_prior = _relax_prior_uses(employee, attendance_date, policy_shift_start, policy_shift_end, relax,
			                                cint(_hr_rule("late.arrival_grace", LATE_ARRIVAL_GRACE_MINUTES, employee)), int(policy.break_minutes or 0), full_day_minimum_hours)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS NP2 relaxation count failed")
			relax = None
	if in_dt:
		allowed_in = datetime.combine(attendance_date, policy_shift_start) + timedelta(minutes=(relax["minutes"] if relax else int(policy.late_coming_grace_minutes or 0)))
		if in_dt > allowed_in:
			# Arriving past the Late Coming threshold is only excused if the employee
			# has an APPROVED self-service "JEW Late Early Application" (Late Coming)
			# covering this exact date - that application can itself only be used up
			# to LATE_EARLY_MONTHLY_REQUEST_CAP times a month (enforced at apply time).
			# Arriving this late with NO such approval on file is not a "warning" - it
			# goes straight to Half Day, every time.
			has_approved_late_coming = bool(frappe.db.exists("JEW Late Early Application", {
				"employee": employee, "application_type": "Late Coming",
				"application_date": attendance_date, "status": "Approved",
			}))
			if np26 and has_approved_late_coming and in_dt.time() > time(11, 0):
				has_approved_late_coming = False   # special late-coming permission only covers arrival up to 11:00 AM
			issues.append({
				"issue_type": "Late Coming", "count": 0, "limit": 0,
				"action": "Warn Only" if has_approved_late_coming else "Mark Half Day",
			})
		# "Late Arrival": the tighter, always-on daily-lateness count described above -
		# fires independently of the "Late Coming" threshold/application check and is
		# evaluated every day the employee is even slightly late, not only once the
		# formal Late Coming grace is exceeded.
		la_grace = cint(_hr_rule("late.arrival_grace", LATE_ARRIVAL_GRACE_MINUTES, employee))
		la_allow = cint(_hr_rule("late.arrival_allow", LATE_ARRIVAL_MONTHLY_ALLOWANCE, employee))
		la_interval = max(cint(_hr_rule("late.arrival_interval", LATE_ARRIVAL_HALF_DAY_INTERVAL, employee)), 1)
		strict_allowed_in = datetime.combine(attendance_date, policy_shift_start) + timedelta(minutes=la_grace)
		np26_late_excused = bool(np26 and in_dt.time() <= _parse_time(_hr_rule("late.approved_until", "11:00", employee), time(11, 0)) and frappe.db.exists("JEW Late Early Application", {
			"employee": employee, "application_type": "Late Coming", "application_date": attendance_date, "status": "Approved"}))
		if (not relax) and in_dt > strict_allowed_in and not np26_late_excused:   # approved special late coming (<= 11:00) is NOT a Late Mark
			la_count = _issue_count(employee, "Late Arrival", attendance_date) + 1
			la_is_half_day_trigger = (
				la_count > la_allow
				and (la_count - la_allow - 1) % la_interval == 0
			)
			hours_complete = bool(out_dt) and working_hours >= full_day_minimum_hours
			la_action = "Mark Half Day" if (la_is_half_day_trigger and not hours_complete) else "Warn Only"
			issues.append({"issue_type": "Late Arrival", "count": la_count, "limit": la_allow, "action": la_action})
	if relax and in_dt:
		r_start = datetime.combine(attendance_date, policy_shift_start)
		r_free = r_start + timedelta(minutes=cint(_hr_rule("late.arrival_grace", LATE_ARRIVAL_GRACE_MINUTES, employee)))
		r_excused = bool(in_dt.time() <= _parse_time(_hr_rule("late.approved_until", "11:00", employee), time(11, 0)) and frappe.db.exists("JEW Late Early Application", {
			"employee": employee, "application_type": "Late Coming", "application_date": attendance_date, "status": "Approved"}))
		if r_free < in_dt <= r_start + timedelta(minutes=relax["minutes"]) and not r_excused:
			relax_late_used = True
			la_count = relax_prior + 1
			hours_complete = bool(out_dt) and working_hours >= full_day_minimum_hours
			issues.append({"issue_type": "Late Arrival", "count": la_count, "limit": relax["allow"],
			               "action": "Mark Half Day" if (la_count > relax["allow"] and not hours_complete) else "Warn Only"})
	if out_dt:
		festival = _get_festival_exemption(attendance_date)
		if festival:
			# Festival day (HR-configured, e.g. Ganesh Chaturthi): checking out at or
			# after the festival's allowed time is fully exempt - no Early Going flag,
			# no monthly count at all. Checking out earlier than that skips the normal
			# grace/monthly-allowance machinery entirely and goes straight to Half Day.
			cutoff_dt = datetime.combine(attendance_date, _festival_cutoff_time(festival, employee))
			if out_dt < cutoff_dt:
				issues.append({
					"issue_type": "Early Going", "count": 0, "limit": 0, "action": "Mark Half Day",
					"festival_exemption": festival.festival_name,
				})
		else:
			allowed_out = datetime.combine(attendance_date, policy_shift_end) - timedelta(minutes=(relax["free_early"] if relax else int(policy.early_going_grace_minutes or 0)))
			# Site staff (NP2-6J Office + Site Time, all sites): a full day's hours (net of the break = Full Day Minimum Hours, e.g. 9:00-18:00 on a 9:30-18:30 shift) means the day is
			# Present - leaving before shift end / the early-going grace is NOT an Early Going when the hours are already complete.
			np26_hours_done = bool(policy.get("shift_name") in SITE_HOURS_DONE_SHIFTS and in_dt and working_hours >= full_day_minimum_hours)
			if out_dt < allowed_out and not np26_hours_done:
				# Same rule as Late Coming above: excused only by an APPROVED self-service
				# Early Going application for this exact date; otherwise straight to Half
				# Day, no free warnings.
				has_approved_early_going = bool(frappe.db.exists("JEW Late Early Application", {
					"employee": employee, "application_type": "Early Going",
					"application_date": attendance_date, "status": "Approved",
				}))
				if np26 and has_approved_early_going and out_dt.time() < _parse_time(_hr_rule("late.approved_early_from", "17:00", employee), time(17, 0)):
					has_approved_early_going = False   # special early-leaving permission only covers leaving from 5:00 PM
				eg_count, eg_limit = 0, 0
				eg_action = "Warn Only" if has_approved_early_going else "Mark Half Day"
				if relax and not has_approved_early_going and out_dt >= datetime.combine(attendance_date, policy_shift_end) - timedelta(minutes=relax["minutes"]):
					eg_count = relax_prior + (1 if relax_late_used else 0) + 1
					eg_limit = relax["allow"]
					eg_action = "Mark Half Day" if eg_count > eg_limit else "Warn Only"
				issues.append({"issue_type": "Early Going", "count": eg_count, "limit": eg_limit, "action": eg_action})
	if in_dt and not out_dt:
		issues.append({"issue_type": "Missing Mark Out", "count": 1, "limit": 0, "action": "Regularization Required"})
	if in_dt and out_dt:
		full_day = full_day_minimum_hours
		half_day = float(policy.half_day_minimum_hours or 4)
		if working_hours < full_day:
			count = _issue_count(employee, "Short Hours", attendance_date) + 1
			limit = int(policy.max_short_hours_allowed_per_month or 0)
			action = policy.action_after_short_hours_limit or "Regularization Required"
			issues.append({
				"issue_type": "Short Hours",
				"count": count,
				"limit": limit,
				"action": action if not limit or count > limit else "Warn Only",
				"working_hours": working_hours,
				"attendance_status": "Half Day / Short Hours" if working_hours >= half_day else "Absent / HR Review",
			})
	# Attendance login/logout grace window — a SEPARATE, tighter grace from the late/early
	# flag grace above. An employee who marks IN within login grace of shift start AND marks
	# OUT within logout grace of shift end is Present regardless of net worked hours (the paid
	# break makes a full attended shift dip below Full Day Minimum Hours by design, so hours
	# must not force a Half Day). Needs both punches; IN-only days are handled elsewhere.
	login_grace = int(policy.get("attendance_login_grace_minute") or 0)
	logout_grace = int(policy.get("attendance_logout_grace_minute") or 0)
	within_grace_window = False
	if in_dt and out_dt:
		latest_login = datetime.combine(attendance_date, policy_shift_start) + timedelta(minutes=login_grace)
		earliest_logout = datetime.combine(attendance_date, policy_shift_end) - timedelta(minutes=logout_grace)
		within_grace_window = in_dt <= latest_login and out_dt >= earliest_logout
	if od_full_cover:
		issues = [i for i in issues if i.get("issue_type") not in _WAIVABLE_ISSUES]
		within_grace_window = True
	od_half, od_office_ok = "", False
	try:
		od_req = _approved_od_half_request(employee, attendance_date)
	except Exception:
		od_req = None
	if od_req:
		od_half = od_req[1] or "On Duty"
		od_office_ok = _office_span_hours(in_dt, out_dt) >= flt(_hr_rule("mark.od_office", OD_HALF_OFFICE_MIN_HOURS, employee))
		skip = ("Late Coming", "Late Arrival") if od_req[1] == "First Half" else ("Early Going",) if od_req[1] == "Second Half" else ()
		issues = [i for i in issues if i.get("issue_type") not in skip and not (od_office_ok and i.get("issue_type") == "Short Hours")]
	status = "Present" if not issues else "Regularization Pending"
	blocked = any(issue.get("action") == "Block Attendance" for issue in issues)
	return {"ok": not blocked, "policy": _policy_payload(policy), "issues": issues, "status": status, "working_hours": working_hours, "within_grace_window": within_grace_window,
	        "od_half": od_half, "od_office_ok": od_office_ok, "od_time": od_time_adj, "od_full_cover": od_full_cover}


def _create_regularization(employee, attendance_date=None, issue_type=None, in_time=None, out_time=None, working_hours=None, policy_action=None, remarks=None, linked_attendance=None, linked_employee_checkin=None):
	if not frappe.db.exists("DocType", "JEW Attendance Regularization"):
		return None
	if not employee or not issue_type:
		return None
	attendance_date = getdate(attendance_date or today())
	existing = frappe.db.get_value(
		"JEW Attendance Regularization",
		{"employee": employee, "attendance_date": attendance_date, "issue_type": issue_type, "status": "Pending"},
		"name",
	)
	doc = frappe.get_doc("JEW Attendance Regularization", existing) if existing else frappe.new_doc("JEW Attendance Regularization")
	doc.employee = employee
	doc.attendance_date = attendance_date
	doc.issue_type = issue_type
	doc.in_time = in_time
	doc.out_time = out_time
	doc.working_hours = working_hours
	doc.policy_action = policy_action or "Regularization Required"
	doc.status = "Pending"
	doc.requested_by = frappe.session.user
	doc.created_by = frappe.session.user
	doc.remarks = remarks
	doc.linked_attendance = linked_attendance
	doc.linked_employee_checkin = linked_employee_checkin
	# Raised by the policy engine / admin tools, NOT an employee's own request - even
	# though mark_attendance runs this inside the employee's own session. The doctype's
	# before_insert skips its self-service rules (issue-type whitelist, mandatory reason,
	# one-per-day, HR email) when this flag is set.
	doc.flags.system_generated = True
	doc.save(ignore_permissions=True)
	_safe_insert_notification(employee, "Regularization pending", f"{issue_type} needs HR review.", "Warning", "JEW Attendance Regularization", doc.name)
	return doc.name


def _attendance_status_from_policy(policy_result):
	"""Grace-driven attendance status. Returns (status, late_entry, early_exit);
	status is None when the day should be left for HR (a Block Attendance issue).

	Rules (all thresholds come from the JEW Shift Attendance Policy so HR can tune them):
	  - Inside the login/logout grace window (marked IN within Attendance Login Grace of
	    shift start AND OUT within Attendance Logout Grace of shift end)
	                                                    -> Present, regardless of hours.
	  - Late in / early out beyond the login/logout window but within the monthly allowance
	    (Max Late/Early ... Per Month)                 -> Present, flagged late/early if
	    beyond Late Coming / Early Going Grace.
	  - Monthly allowance exceeded (Action After ... = Mark Half Day / Mark LWP)
	                                                    -> Half Day (flagged).
	  - Beyond grace AND worked less than Half Day Minimum Hours -> Half Day.
	  - Short hours alone (shift net span below Full Day Minimum Hours) does NOT
	    downgrade a punctual day — that is a shift-config artifact (break time), not
	    the employee being late.

	Note the two independent graces: Attendance Login/Logout Grace decides Present here;
	Late Coming / Early Going Grace only sets the late_entry/early_exit flags and feeds the
	monthly Mark-Half-Day limit."""
	if not policy_result or policy_result.get("status") == "Shift Policy Missing":
		return "Present", 0, 0  # no policy configured -> a completed checkout counts as Present
	if not policy_result.get("ok"):
		return None, 0, 0  # a "Block Attendance" issue -> leave for regularization / HR
	if policy_result.get("shift_duty"):
		# shift duty: full day's hours -> Present, Half Day hours -> Half Day, less -> HR decides (Short Hours record)
		if policy_result.get("within_grace_window"):
			return "Present", 0, 0
		return ("Half Day", 0, 0) if policy_result.get("half_ok") else (None, 0, 0)
	if policy_result.get("od_half") and policy_result.get("od_office_ok"):
		return "Present", 0, 0      # half On Duty + office for the other half = a full day
	issues = policy_result.get("issues") or []
	late = any(i.get("issue_type") == "Late Coming" for i in issues)
	early = any(i.get("issue_type") == "Early Going" for i in issues)
	le, ee = (1 if late else 0), (1 if early else 0)
	wh = float(policy_result.get("working_hours") or 0)
	half = float((policy_result.get("policy") or {}).get("half_day_minimum_hours") or 4)
	short = next((i for i in issues if i.get("issue_type") == "Short Hours"), None)
	very_short = bool(short and str(short.get("attendance_status") or "").startswith("Absent"))
	limit_half = any(
		i.get("action") in ("Mark Half Day", "Mark LWP") and i.get("issue_type") in ("Late Coming", "Early Going")
		for i in issues
	)
	if policy_result.get("within_grace_window"):
		return "Present", le, ee    # IN/OUT inside the login/logout grace window -> Present, hours ignored
	if limit_half:
		return "Half Day", le, ee   # exceeded the allowed late/early count for the month
	if (late or early) and (very_short or wh < half):
		return "Half Day", le, ee   # beyond grace AND worked less than half a day
	return "Present", le, ee        # outside the window but within the monthly allowance


def _ensure_attendance(employee, attendance_date, in_time=None, out_time=None, policy_result=None, shift=None):
	"""Create + submit an Attendance for a completed (checked-out) day when one
	does not already exist. Best-effort: never raises, so it can never block the
	checkout. Days already marked (On Leave / holiday / existing attendance) are
	skipped — HRMS's own validation is caught and treated as a skip."""
	attendance_date = getdate(attendance_date)
	if frappe.db.exists("Attendance", {"employee": employee, "attendance_date": attendance_date, "docstatus": ["<", 2]}):
		try:
			_finalize_od_half_present(employee, attendance_date, in_time, out_time, policy_result)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS OD half finalize failed")
		return {"skipped": "already_exists"}
	status, late_entry, early_exit = _attendance_status_from_policy(policy_result)
	if not status:
		return {"skipped": "hr_review"}
	emp = frappe.db.get_value("Employee", employee, ["company", "status"], as_dict=True) or frappe._dict()
	if emp.get("status") and emp.status != "Active":
		return {"skipped": "inactive"}
	try:
		doc = frappe.new_doc("Attendance")
		doc.employee = employee
		if emp.get("company"):
			doc.company = emp.company
		doc.attendance_date = attendance_date
		doc.status = status
		if late_entry and doc.meta.has_field("late_entry"):
			doc.late_entry = 1
		if early_exit and doc.meta.has_field("early_exit"):
			doc.early_exit = 1
		if doc.meta.has_field("working_hours"):
			doc.working_hours = (policy_result or {}).get("working_hours") or 0
		if in_time and doc.meta.has_field("in_time"):
			doc.in_time = in_time
		if out_time and doc.meta.has_field("out_time"):
			doc.out_time = out_time
		if shift and doc.meta.has_field("shift"):
			doc.shift = shift
		doc.insert(ignore_permissions=True)
		doc.submit()
		return {"attendance": doc.name, "status": status}
	except Exception as exc:
		# Leave/holiday overlap, duplicate, etc. -> skip quietly (Frappe rolls the
		# failed insert back to its savepoint, leaving the checkin/regularization intact).
		return {"skipped": "not_marked", "reason": str(exc)[:140]}


def _company_holidays(company, cache):
	if company in cache:
		return cache[company]
	hl = frappe.db.get_value("Company", company, "default_holiday_list")
	dates = set(str(h.holiday_date) for h in frappe.get_all("Holiday", filters={"parent": hl}, fields=["holiday_date"])) if hl else set()
	cache[company] = dates
	return dates


def _mark_absent_unmarked(window_start, today_d, summary):
	"""Mark Absent for app-users (employees who have ever checked in) on PAST working
	days in the window where they neither checked in nor already have attendance/leave.
	Working days come from the company's default Holiday List, so weekly-offs and
	holidays are never marked Absent. Scoped to app-users only — employees who never
	use the app are left untouched."""
	first = {}
	for c in frappe.get_all("Employee Checkin", fields=["employee", "time"], order_by="time"):
		first.setdefault(c.employee, getdate(c.time))
	if not first:
		return
	onleave = set()
	for la in frappe.get_all("Leave Application",
	                         filters={"employee": ["in", list(first.keys())], "docstatus": 1, "to_date": [">=", str(window_start)]},
	                         fields=["employee", "from_date", "to_date", "status"]):
		js = frappe.db.get_value("Leave Application", {"employee": la.employee, "from_date": la.from_date}, "jew_hrms_approval_status")
		if not (la.status == "Approved" or js == "Approved"):
			continue
		d, end = getdate(la.from_date), getdate(la.to_date)
		while d <= end:
			onleave.add((la.employee, str(d))); d = add_to_date(d, days=1)
	hol_cache = {}
	for emp, fdate in first.items():
		if (frappe.db.get_value("Employee", emp, "status") or "Active") != "Active":
			continue
		company = frappe.db.get_value("Employee", emp, "company")
		hols = _company_holidays(company, hol_cache)
		d = max(getdate(window_start), fdate)
		while d < today_d:  # never today
			ds = str(d)
			# Never mark Absent for a day the employee actually checked in on - an IN
			# with no OUT is a missed check-out (handled by the Missing Mark Out
			# regularization), NOT an absence. Leave such days unmarked for HR.
			has_checkin = frappe.db.exists("Employee Checkin", {"employee": emp, "time": ["between", [ds + " 00:00:00", ds + " 23:59:59"]]})
			if ds in hols or (emp, ds) in onleave or has_checkin or frappe.db.exists("Attendance", {"employee": emp, "attendance_date": ds, "docstatus": ["<", 2]}):
				d = add_to_date(d, days=1); continue
			try:
				doc = frappe.new_doc("Attendance"); doc.employee = emp; doc.company = company
				doc.attendance_date = ds; doc.status = "Absent"
				doc.insert(ignore_permissions=True); doc.submit()
				summary["absent"] = summary.get("absent", 0) + 1
			except Exception:
				pass
			d = add_to_date(d, days=1)


def process_missing_attendance(days_back=None):
	"""Daily reconciliation of past days that have check-ins but no Attendance.

	- IN + OUT  -> mark per the shift policy (safety net if the inline check-out mark was missed).
	- IN only   -> mark Present + raise a 'Missing Mark Out' regularization for HR
	               (employee was verified on-site at check-in; HR can adjust if needed).

	Idempotent (days already marked are skipped) and never touches today (its
	check-out may still arrive). Scheduled via hooks `daily`; also safe to run manually."""
	today_d = getdate(today())
	window_start = add_to_date(today_d, days=-int(days_back or cint(_hr_rule("mark.lookback", 30)) or 30))
	checkins = frappe.get_all(
		"Employee Checkin",
		filters={"time": [">=", window_start]},
		fields=["employee", "employee_name", "log_type", "time", "shift"],
		order_by="time",
	)
	days = {}
	for c in checkins:
		d = getdate(c.time)
		if d >= today_d:
			continue  # don't finalise today; its check-out may still come
		key = (c.employee, str(d))
		e = days.setdefault(key, {"in": None, "out": None, "shift": c.shift})
		if c.log_type == "IN" and not e["in"]:
			e["in"] = c.time
		if c.log_type == "OUT":
			e["out"] = c.time
		if c.shift:
			e["shift"] = c.shift
	summary = {"present": 0, "half_day": 0, "in_only_present": 0, "skipped": 0, "absent": 0}
	shift_duty = {}
	for (emp, d), v in days.items():
		if not v["in"]:
			continue
		if frappe.db.exists("Attendance", {"employee": emp, "attendance_date": d, "docstatus": ["<", 2]}):
			summary["skipped"] += 1
			continue
		if emp not in shift_duty:
			shift_duty[emp] = _shift_pairs(emp)
		if shift_duty[emp]:
			# shift duty: the day's own sessions - a night shift's Mark Out falls on the next morning
			sd = _shift_day_summary(emp, d)
			if sd["sessions"]:
				v["in"], v["out"] = sd["first_in"], sd["last_out"]
		shift = v["shift"] or frappe.db.get_value("Employee", emp, "default_shift")
		if v["out"]:
			pr = _evaluate_attendance_policy(emp, d, v["in"], v["out"], shift)
			res = _ensure_attendance(emp, d, v["in"], v["out"], pr, shift)
			if res.get("status") == "Present":
				summary["present"] += 1
			elif res.get("status") == "Half Day":
				summary["half_day"] += 1
			else:
				summary["skipped"] += 1
		else:
			# IN only: do NOT auto-mark Present - just raise the "Missing Mark
			# Out" regularization and leave Attendance for HR to decide once
			# they confirm the actual check-out time (_create_regularization
			# is idempotent, so re-running this nightly job just updates the
			# same Pending record instead of creating duplicates).
			# Employee raises their OWN Missing Mark Out regularization (self-service);
			# the nightly job no longer auto-creates it (per HR instruction). The day
			# stays unmarked (never Absent - mark_absent_unmarked skips check-in days)
			# until the employee files their request and HR approves it.
			summary["in_only_skipped"] = summary.get("in_only_skipped", 0) + 1
	# requests decided as Present / Half Day / Absent / Late / Early while the day was still ahead: mark yesterday now
	try:
		summary["day_decisions"] = apply_due_day_decisions(add_to_date(today_d, days=-1))
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS apply_due_day_decisions failed")
	# Mondays: last week's fraud report to HR (10 Dec 2026)
	if today_d.weekday() == 0:
		try:
			send_weekly_fraud_report()
			summary["fraud_report"] = "sent"
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS weekly fraud report failed")
	# app-users' unmarked working days -> Absent (safe scope: holidays/leave/existing skipped)
	_mark_absent_unmarked(window_start, today_d, summary)
	frappe.db.commit()
	if _rules_on():
		try:
			summary["custom_rules"] = _re().run_daily()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="JEW HRMS rule engine daily run failed", message=traceback.format_exc())
	_attendance_logger().info("process_missing_attendance " + json.dumps(summary, default=str))
	return summary


@frappe.whitelist(allow_guest=True)
def login(email=None, password=None, device_id=None):
	# 25 Dec 2026: phone keyboards put a space after a dot ("name. surname"); no login id or email has a space, so drop them.
	# The password is never changed.
	email = "".join(str(email or "").split())
	# other spellings accepted for a person: site_config jew_login_aliases {"typed id": "user"}. Used only when no account has the
	# typed id; password, lock and registered phone are checked as always.
	alias = (frappe.conf.get("jew_login_aliases") or {}).get(email.lower())
	if alias and not frappe.db.exists("User", email) and not frappe.db.exists("User", {"username": email}):
		email = alias
	if not email or not password:
		return _fail("Email and password are required", "validation_error")
	try:
		manager = LoginManager()
		manager.authenticate(user=email, pwd=password)
		# 10 Dec 2026 login lock: right password, but not on this phone / browser (see _login_phone_block) - no session is made
		blocked = _login_phone_block(manager.user, device_id)
		if blocked:
			frappe.local.response.http_status_code = 403
			return _fail(blocked[0], blocked[1])
		manager.post_login()
		return _ok({"user": frappe.session.user, "roles": list(_roles())}, "Login successful")
	except Exception:
		frappe.local.response.http_status_code = 401
		return _fail("Invalid login", "permission_denied")


@frappe.whitelist()
def get_session_user(device_id=None):
	_require_login()
	# 10 Dec 2026 login lock: a session opened on a wrong phone / browser (incognito, desk login, before the lock) is logged out
	blocked = _login_phone_block(frappe.session.user, device_id)
	if blocked:
		try:
			frappe.local.login_manager.logout()
		except Exception:
			pass
		frappe.local.response.http_status_code = 403
		return _fail(blocked[0], blocked[1])
	employee = _get_employee_for_user()
	if not employee:
		# 29 Dec 2026: the record of this login was merged into another one - link it again, so Mark In is there
		from jew_hrms_mobile import employee_link
		employee = employee_link.relink_lost_login(frappe.session.user)
	return _ok({"user": frappe.session.user, "roles": list(_roles()), "employee": _employee_payload(employee) if employee else None})


@frappe.whitelist()
def capabilities():
	_require_login()
	employee = _get_employee_for_user()
	is_admin = _is_admin()
	is_approver = _is_approver()
	is_owner = _is_owner()
	is_hr = _is_hr()
	is_dept_head = _is_any_dept_head()
	is_viewer = bool(_attendance_viewer_ids())   # 16 Dec 2026: view-only staff list (Admin tab: Employees + Attendance calendar)
	has_employee = bool(employee)
	return {
		"can_mark_attendance": has_employee,
		"can_apply_leave": has_employee,
		"can_apply_late_early": has_employee,
		"can_request_regularization": has_employee,
		"can_apply_on_duty": has_employee,
		"can_approve_on_duty": _can_access_admin() or _od_is_approver(),
		"can_register_face": is_admin or is_dept_head,
		"can_self_register_face": bool(employee) and _face_approval.self_register_enabled(employee.name),
		"can_approve_face": _face_approval.can_approve(),
		"can_approve_phone": bool(is_dept_head or _is_workflow_hr() or _can_access_admin()),   # 10 Dec 2026: Phone approvals
		"can_manage_locations": is_admin or is_dept_head,
		"can_manage_masters": is_admin or is_dept_head,
		"can_apply_leave_for_others": _can_access_admin(),
		"can_approve_leave": (is_approver and _can_access_admin()) or is_dept_head,
		"can_approve_late_early": is_dept_head,
		"can_approve_late_early_hr": _is_workflow_hr(),
		"can_decide_cancellations": _is_workflow_hr(),
		"can_view_admin": _can_access_admin() or is_dept_head or is_viewer,
		"is_attendance_viewer": is_viewer,
		"can_manage_leave_policy": is_admin or is_hr,
		"can_manage_shift_policy": is_admin or is_hr,
		"can_manage_regularization": is_admin or is_hr,
		"can_view_approvers": _can_access_admin(),
		"can_view_my_decisions": bool(is_dept_head or _can_access_admin() or _od_is_approver()),
		"can_cancel_team_leave": bool(is_dept_head or _is_workflow_hr() or _is_workflow_md()),
		"my_approvers": _my_approvers(employee) if employee else {},
		"is_admin": is_admin,
		"is_hr": is_hr,
		"is_owner": is_owner,
		"is_dept_head": is_dept_head,
		"approval_level": "owner" if is_owner else ("hr" if is_hr else "employee"),
	}


@frappe.whitelist()
def get_employee_profile(employee=None):
	doc = _require_employee(employee)
	payload = _employee_payload(doc)
	payload["face_status"] = get_face_status(doc.name)
	payload["locations"] = get_employee_locations(doc.name).get("locations", [])
	payload["approvers"] = _my_approvers(doc)
	return _ok({"employee_profile": payload})


@frappe.whitelist()
def get_dashboard():
	employee = _get_current_employee()
	status = _attendance_status_payload(employee)
	leave_balance = []
	try:
		# NOTE: a Leave Allocation's "unused_leaves" field is the carry-forward amount
		# (leaves brought over from the previous period, usually 0) - NOT the live
		# remaining balance. Reading it made the dashboard show "0 days" even when the
		# employee still had leaves left. _employee_selectable_leave_types computes the
		# real remaining per type (allocated minus taken, via get_leave_balance_on) and
		# returns it in unused_leaves/balance, matching the Leave screen.
		leave_balance, _sel = _employee_selectable_leave_types(employee.name)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS dashboard leave balance failed")
		leave_balance = []
	hide_bal = _np26_is_site_employee(employee.name)
	if hide_bal:
		leave_balance = []
	return _ok({
		"hide_leave_balance": hide_bal,
		"employee": _employee_payload(employee),
		"today": {
			"date": today(),
			"checkin": status["checkin"],
			"checkout": status["checkout"],
			"status": "Completed" if status["status"] == "completed" else ("In" if status["status"] == "in" else ("Shift done" if status["status"] == "shift_done" else "Not Marked")),
		},
		"attendance_status": status,
		"shift": employee.get("default_shift"),
		"leave_balance": leave_balance,
		"face_status": status["face_status"],
		"location_status": status["location_details"],
		"location_state": status["location_status"],
	})


@frappe.whitelist()
def get_today_attendance_status():
	employee = _get_current_employee()
	return _ok(_attendance_status_payload(employee))


@frappe.whitelist()
def check_my_geofence(latitude=None, longitude=None, accuracy=None):
	"""12 Dec 2026 - attendance screen card (Geofence / Range / You): READ-ONLY. Runs the same geofence rule as the punch
	(_geofence_result) on the phone's current GPS point and returns the site the phone is inside (else the nearest one), its
	range and the distance. Changes nothing; the punch is still checked on the server as before."""
	employee = _get_current_employee()
	if _location_optional(employee.name):
		return _ok({"optional": True})
	try:
		lat, lng = float(latitude), float(longitude)
	except Exception:
		return _fail("Location is required.", "validation_error")
	geo = _geofence_result(employee.name, lat, lng)
	near = geo.get("nearest_location") or {}
	return _ok({"optional": False, "assigned": geo.get("code") != "location_not_assigned", "inside": bool(geo.get("allowed")),
	            "site": (near.get("location_name") or "").strip(), "radius": near.get("radius_meter"), "distance": near.get("distance_meter")})


@frappe.whitelist()
def my_last_punch_place():
	"""12 Dec 2026 - attendance card once the day is done: today's last punch - site, range, distance (READ-ONLY, from Punch audit)."""
	employee = _get_current_employee()
	r = frappe.db.get_value("JEW Punch Audit", {"employee": employee.name, "punch_time": [">=", today()]},
	                        ["log_type", "punch_time", "location_name", "distance_m", "radius_m"], as_dict=True, order_by="punch_time desc")
	if not r:
		return _ok({"found": False})
	dist, rad = flt(r.distance_m), flt(r.radius_m)
	return _ok({"found": True, "log_type": r.log_type, "time": get_datetime(r.punch_time).strftime("%H:%M"),
	            "site": (r.location_name or "").strip(), "radius": rad, "distance": dist, "inside": bool(rad) and dist <= rad})


@frappe.whitelist()
def liveness_start(type=None, employee=None):
	"""Called by the attendance screen before it films the live-scan burst. On a site that does not use
	active liveness it answers {"enabled": False} and the app takes its normal single-selfie path. On a site
	with jew_hrms_liveness_mode = "active" it returns a fresh RANDOM challenge (see liveness_active.py)."""
	try:
		from jew_hrms_mobile import liveness_active, liveness_service
		scope = "att"
		if employee:
			# face REGISTRATION: an admin / dept head films the person being enrolled, so the challenge is
			# bound to THAT employee (not to the logged-in admin) and to the separate "reg" scope.
			# Registration follows the site-wide switch only (a per-employee switch never films enrolment).
			if not liveness_service.active_enabled():
				return _ok({"enabled": False})
			_require_login()
			if not frappe.db.exists("Employee", employee) or not (_can_manage_employee(employee) or _face_approval.is_self_registrant(employee)):
				return _fail("You do not have permission for this employee.", "permission_denied")
			subject, scope = employee, "reg"
		else:
			subject = _get_current_employee().name
			# Mark In / Mark Out: the whole site on "active", or this employee's own live-check switch
			if not liveness_service.active_for(subject):
				return _ok({"enabled": False})
		locked = liveness_active.lockout_message(subject, scope)
		if locked:
			return _ok({"enabled": True, "locked": True, "message": locked})
		return _ok({"enabled": True, "locked": False, **liveness_active.new_challenge(subject, scope)})
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS liveness_start failed")
		# the server still enforces active liveness inside mark_attendance, so this cannot let a punch through
		return _ok({"enabled": False})


@frappe.whitelist()
def mark_attendance(type=None, image_data=None, latitude=None, longitude=None, accuracy=None, face_image=None, timestamp=None, liveness_challenge=None, liveness_frames=None, device_id=None, client_timings=None):
	_t_start = _perf()
	_face_ms = None
	context = {
		"user": frappe.session.user,
		"requested_type": (type or "").upper().strip(),
		"latitude": latitude,
		"longitude": longitude,
		"accuracy": accuracy,
		"has_face_image": bool(face_image or image_data),
	}
	try:
		employee = _get_current_employee()
		context.update({"employee": employee.name, "employee_name": employee.employee_name})
	except Exception:
		context["exception"] = traceback.format_exc()
		_log_attendance_debug("employee_resolution_failed", context)
		return _fail("Employee not linked to current user.", "employee_not_linked")

	try:
		if employee.get("status") and employee.status != "Active":
			_log_attendance_debug("inactive_employee", context)
			return _fail("Employee is inactive.", "permission_denied")

		companies = _employee_companies_for_user(frappe.session.user)
		if len(companies) > 1:
			_log_attendance_debug("multi_company_conflict", {**context, "companies": sorted(companies)})
			return _fail(
				"Your account is linked to Employee records in more than one company. Please contact HR to resolve this before marking attendance.",
				"multi_company_conflict",
			)

		log_type, sequence_code, sequence_message = _attendance_sequence(employee.name, type)
		context["resolved_log_type"] = log_type
		if not log_type:
			_log_attendance_debug("attendance_sequence_blocked", context)
			return _fail(sequence_message, sequence_code)

		# 10 Dec 2026: Mark Out only N minutes after the Mark In it closes (Rules Center "mark.min_out_minutes", 0 = off) -
		# stops marking IN and OUT together to show a "complete" day
		if log_type == "OUT":
			_min_out = cint(_hr_rule("mark.min_out_minutes", MIN_OUT_MINUTES, employee.name))
			if _min_out > 0:
				_last_in = frappe.db.sql("select max(time) from `tabEmployee Checkin` where employee = %s and log_type = 'IN' and time > %s",
				                         (employee.name, add_to_date(now_datetime(), days=-1)))[0][0]
				if _last_in and (now_datetime() - get_datetime(_last_in)).total_seconds() < _min_out * 60:
					_log_attendance_debug("out_too_soon", context)
					return _fail("Mark Out is allowed only {0} minutes after Mark In (you marked in at {1}).".format(_min_out, get_datetime(_last_in).strftime("%H:%M")), "out_too_soon")

		# One phone = one employee: a phone (app device id) that another employee punched from in the last
		# "mark.device_days" days cannot punch for this employee (logging in with several IDs on one phone).
		_other = _device_other_employee(employee.name, device_id)
		if _other:
			context.update({"device_used_by": _other.get("employee")})
			_log_attendance_debug("shared_device_blocked", context)
			_alert_dept_head(employee, "Shared phone blocked - your staff", "{0} ({1}) tried Mark {2} at {3} on a phone already used by {4}. The punch was refused.".format(
				employee.employee_name, employee.name, log_type.title(), now_datetime().strftime("%H:%M"), _other.get("employee_name") or _other.get("employee")))
			_fraud_alert(employee, "shared_phone", "Tried Mark {0} on a phone that {1} ({2}) uses for attendance.".format(
				log_type.title(), _other.get("employee_name") or _other.get("employee"), _other.get("employee")), details={"Phone (app id)": device_id})
			return _fail("This phone is already used for attendance by {0}. One phone can mark attendance for only one employee. Use your own phone or contact HR.".format(
				_other.get("employee_name") or _other.get("employee")), "shared_device_blocked")
		# 10 Dec 2026: phone binding - only the employee's registered phone; another phone needs Dept Head approval (_phone_check)
		_phone_msg = _phone_check(employee, device_id)
		if _phone_msg:
			context.update({"device_id": device_id})
			_log_attendance_debug("new_phone_blocked", context)
			return _fail(_phone_msg, "new_phone_pending")

		face_profile = _active_face(employee.name)
		context["face_template_exists"] = bool(face_profile)
		if not face_profile:
			_log_attendance_debug("face_template_missing", context)
			return _fail("Face is not registered.", "face_not_registered")

		# ACTIVE liveness (only sites with jew_hrms_liveness_mode = "active"): the server verifies the filmed
		# challenge burst and picks the frontal frame used for the face match itself - whatever image the
		# client sent as face_image is ignored, so a photo cannot be slipped in next to a live burst.
		from jew_hrms_mobile import liveness_active, liveness_service
		live_encoding, _live_passive = None, None
		if liveness_service.active_for(employee.name):
			live_ok, live_res = liveness_active.verify_active(employee.name, liveness_challenge, liveness_frames)
			context["liveness_code"] = live_res.get("code")
			if not live_ok:
				_log_attendance_debug("liveness_failed", context)
				# 10 Dec 2026: the failure that locked the live scan (blink signal missed again and again - a video / photo
				# cannot follow the random signal) is mailed to the Dept Head + HR
				try:
					# 11 Dec 2026: nobody is LOCKED any more (unlimited retries, site_config jew_hrms_liveness_max_failures = 0) - the mail goes
					# at the Nth failed scan in a row instead (site_config jew_hrms_liveness_alert_failures, default 6), still once a day
					_n = liveness_active.failure_count(employee.name, "att")
					if live_res.get("code") != "liveness_locked" and _n >= max(1, cint(frappe.conf.get("jew_hrms_liveness_alert_failures") or 6)):
						_fraud_alert(employee, "scan_lockout", "The live scan failed {0} times in a row (last reason: {1}). The employee was NOT blocked and can keep trying. "
						             "A video or photo held to the camera cannot follow the random blink signal.".format(_n, live_res.get("reason") or live_res.get("code")),
						             refused=False, details={"Phone (app id)": device_id})
				except Exception:
					pass
				return _fail(live_res.get("message"), live_res.get("code", "liveness_failed"))
			face_image, image_data, live_encoding = live_res["frame"], None, live_res.get("encoding")
			_live_passive = live_res.get("passive")

		image_payload = face_image or image_data
		if not image_payload:
			_log_attendance_debug("face_image_missing", context)
			return _fail("No face detected. Please keep your face inside the frame.", "no_face_detected")

		_t_face = _perf()
		matched, face_result = _verify_face(employee.name, image_payload, encoding=live_encoding, with_encoding=True)
		_punch_encoding = face_result.pop("_encoding", None) if isinstance(face_result, dict) else None   # never sent back / stored
		# 05-12-2026: keep the live scan's photo / screen score for Punch audit (flag "SCREEN"; never blocks)
		if _live_passive and isinstance(face_result, dict) and not face_result.get("liveness"):
			face_result["liveness"] = _live_passive
		_face_ms = (_perf() - _t_face) * 1000
		context.update({
			"face_detected_count": face_result.get("face_detected_count"),
			"face_distance": face_result.get("distance"),
			"threshold": face_result.get("threshold"),
			"matched": bool(matched),
			"face_code": face_result.get("code"),
		})

		# 10 Dec 2026: STRICT identity with SFace (sface_service; Rules Center "a.face_engine" = "SFace strict"): the face must match
		# the logged-in employee AND he must be the best match among ALL registered faces. When SFace cannot decide (no models,
		# no SFace feature for this employee, no face found) the dlib result above stays.
		_sf = None
		# only a plain match / no-match is re-decided; any other refusal of the check above (two faces, photo / screen, ...) stays
		if face_result.get("code") in ("success", "face_not_matched") and str(_hr_rule("a.face_engine", "SFace strict", employee.name) or "SFace strict") == "SFace strict":
			try:
				from jew_hrms_mobile import sface_service
				_sf = sface_service.identify(employee.name, image_payload, flt(_hr_rule("a.sface_min", sface_service.SFACE_MIN)) or sface_service.SFACE_MIN,
				                             flt(_hr_rule("a.sface_other_min", sface_service.SFACE_OTHER_MIN)) or sface_service.SFACE_OTHER_MIN,
				                             flt(_hr_rule("a.sface_other_margin", sface_service.SFACE_OTHER_MARGIN)) or sface_service.SFACE_OTHER_MARGIN)
			except Exception:
				_sf = None
				frappe.log_error(frappe.get_traceback(), "JEW HRMS SFace identity failed")
		if _sf:
			face_result["sface"] = {"own": _sf["own"], "min": _sf["min"], "reason": _sf["reason"]}   # the other employee is never sent to the phone
			context.update({"sface_own": _sf["own"], "sface_other": _sf["other"], "sface_other_sim": _sf["other_sim"], "sface_reason": _sf["reason"]})
			if _sf["reason"] == "other_employee":
				_o_name = frappe.db.get_value("Employee", _sf["other"], "employee_name") or _sf["other"]
				_o_msg = "{0} ({1}) tried Mark {2} at {3} with a face that matches {4} ({5}). The punch was refused.".format(
					employee.employee_name, employee.name, log_type.title(), now_datetime().strftime("%H:%M"), _o_name, _sf["other"])
				_alert_dept_head(employee, "Someone else's face - your staff", _o_msg)
				try:
					_alert_dept_head(frappe.get_doc("Employee", _sf["other"]), "Someone else's face - your staff", _o_msg)
				except Exception:
					pass
				_fraud_alert(employee, "other_face", "Tried Mark {0} with a face that is {1} ({2}): SFace match {3} for {1}, only {4} for this employee.".format(
					log_type.title(), _o_name, _sf["other"], _sf["other_sim"], _sf["own"]), photo=image_payload, details={"Phone (app id)": device_id})
				_log_attendance_debug("sface_other_employee", context)
				return _fail("This face matches another employee ({0}). Every employee must mark attendance with their own face. Please contact your Dept Head.".format(_o_name),
				             "face_other_employee", {"face": face_result})
			matched = bool(_sf["ok"])
			context["matched"] = matched
			if matched:
				face_result.update({"ok": True, "matched": True, "code": "success"})
			else:
				face_result.update({"ok": False, "matched": False, "code": "face_not_matched", "message": "Face did not match. Please scan again with a clear face image."})

		if not matched:
			_log_attendance_debug("face_verification_failed", context)
			# 10 Dec 2026: a refused face that is clearly ANOTHER employee (e.g. Vinayak on Vishnu's phone) is mailed too
			_nm = None
			try:
				if not _sf and face_result.get("distance") is not None and str(_hr_rule("a.lookalike", "Block", employee.name) or "Block") != "Off":
					_nm = _lookalike_other(employee.name, _punch_encoding, face_result.get("distance"))
					if _nm:
						_nm_name = frappe.db.get_value("Employee", _nm[0], "employee_name") or _nm[0]
						_fraud_alert(employee, "other_face", "Tried Mark {0} with a face that is {1} ({2}): face match {3} for this employee, {4} for {1}.".format(
							log_type.title(), _nm_name, _nm[0], face_result.get("distance"), _nm[1]), photo=image_payload, details={"Phone (app id)": device_id})
			except Exception:
				frappe.log_error(frappe.get_traceback(), "JEW HRMS refused-face alert failed")
			# and 3 face failures in one day (somebody else trying, or a bad registered photo) - mail with the last photo
			try:
				if face_result.get("distance") is not None:
					_fk = "jew_face_fail:{0}:{1}".format(employee.name, today())
					_fn = cint(frappe.cache().get_value(_fk)) + 1
					frappe.cache().set_value(_fk, _fn, expires_in_sec=26 * 3600)
					if _fn >= 3 and not _nm:
						_fraud_alert(employee, "face_fail", "The face did not match {0} times today (last face match {1}, limit {2}). Somebody else may be trying, "
						             "or the registered photo needs to be taken again.".format(
						                 _fn, ("SFace {0}".format(_sf["own"]) if _sf else face_result.get("distance")), (_sf["min"] if _sf else face_result.get("threshold"))),
						             photo=image_payload, details={"Phone (app id)": device_id})
			except Exception:
				frappe.log_error(frappe.get_traceback(), "JEW HRMS face-fail alert failed")
			return _fail(face_result.get("message", "Face did not match. Please scan again with a clear face image."), face_result.get("code", "face_not_matched"), {"face": face_result})

		# 10 Dec 2026: someone else's face (look-alike check, see _lookalike_other) - Rules Center "a.lookalike"
		_la, _la_mode = None, "Off"
		try:
			_la_mode = str(_hr_rule("a.lookalike", "Block", employee.name) or "Block")
			if _la_mode != "Off" and not _sf:   # SFace strict above already made sure nobody else is a better match
				_la = _lookalike_other(employee.name, _punch_encoding, face_result.get("distance"))
		except Exception:
			_la = None
			frappe.log_error(frappe.get_traceback(), "JEW HRMS look-alike check failed")
		if _la:
			_other_name = frappe.db.get_value("Employee", _la[0], "employee_name") or _la[0]
			context.update({"lookalike_employee": _la[0], "lookalike_distance": _la[1], "lookalike_mode": _la_mode})
			_la_msg = "{0} ({1}) tried Mark {2} at {3} with a face that matches {4} ({5}). {6}".format(
				employee.employee_name, employee.name, log_type.title(), now_datetime().strftime("%H:%M"), _other_name, _la[0],
				"The punch was refused." if _la_mode == "Block" else "The punch was allowed - please check it.")
			_alert_dept_head(employee, "Someone else's face - your staff", _la_msg)
			try:
				_alert_dept_head(frappe.get_doc("Employee", _la[0]), "Someone else's face - your staff", _la_msg)
			except Exception:
				pass
			_fraud_alert(employee, "other_face", "Tried Mark {0} with a face that is {1} ({2}): face match {3} for this employee, {4} for {1}.".format(
				log_type.title(), _other_name, _la[0], face_result.get("distance"), _la[1]), refused=(_la_mode == "Block"), photo=image_payload,
				details={"Phone (app id)": device_id})
			if _la_mode == "Block":
				_log_attendance_debug("lookalike_blocked", context)
				return _fail("This face matches another employee ({0}). Every employee must mark attendance with their own face. Please contact your Dept Head.".format(_other_name),
				             "face_other_employee", {"face": face_result})
			_log_attendance_debug("lookalike_flagged", context)

		locations = _assigned_locations(employee.name)
		context["assigned_locations_count"] = len(locations)
		if not locations and not _location_optional(employee.name):
			_log_attendance_debug("location_not_assigned", context)
			return _fail(_location_missing_message(employee.name), "location_not_assigned")

		geo = _geofence_result(employee.name, latitude, longitude)
		nearest = geo.get("nearest_location") or {}
		context.update({
			"nearest_location": nearest.get("location_name") or nearest.get("name"),
			"distance_meter": nearest.get("distance_meter"),
			"radius_meter": nearest.get("radius_meter"),
			"geofence_allowed": bool(geo.get("allowed")),
			"geofence_code": geo.get("code"),
		})
		if not geo.get("allowed"):
			_log_attendance_debug("geofence_failed", context)
			return _fail(geo.get("message", "You are outside assigned location."), geo.get("code", "outside_location"), {"geofence": geo})

		checkin_time = _checkin_datetime(timestamp)
		_clock_diff = int((checkin_time - now_datetime()).total_seconds())
		# HR Rules Center "mark.phone_time_max" (minutes, 0 = off) and "mark.server_time" (punch time = server clock).
		_max_diff = cint(_hr_rule("mark.phone_time_max", PHONE_TIME_MAX_DIFF_SECONDS // 60, employee.name)) * 60
		if _max_diff > 0 and abs(_clock_diff) > _max_diff:
			context.update({"phone_time": str(checkin_time), "clock_diff_seconds": _clock_diff})
			_log_attendance_debug("phone_time_mismatch", context)
			return _fail("Your phone date / time is wrong by {0} minutes. Turn ON 'Automatic date & time' in phone Settings, then mark attendance again.".format(round(abs(_clock_diff) / 60.0)), "phone_time_mismatch")
		if cint(_hr_rule("mark.server_time", 1, employee.name)):
			checkin_time = now_datetime()   # the phone's own time stays in Punch audit (client_time / clock drift)
		_mock = _mock_gps_reason(employee.name, latitude, longitude, accuracy)
		if _mock:
			context.update({"mock_gps": _mock})
			_log_attendance_debug("mock_gps_blocked", context)
			_alert_dept_head(employee, "Fake GPS blocked - your staff", "{0} ({1}) tried Mark {2} at {3} with a fake GPS location. The punch was refused.".format(
				employee.employee_name, employee.name, log_type.title(), now_datetime().strftime("%H:%M")))
			_fraud_alert(employee, "fake_gps", "Tried Mark {0} with a fake / mock GPS location ({1}).".format(log_type.title(), _mock), photo=image_payload,
			             details={"Location sent": "{0}, {1} (accuracy {2} m)".format(latitude, longitude, accuracy), "Nearest site": context.get("nearest_location"), "Phone (app id)": device_id})
			return _fail("Fake / mock GPS location found ({0}). Turn OFF any fake-location app and 'Mock location app' in phone Developer options, keep Location ON, then mark attendance again.".format(_mock), "mock_gps_detected")
		_rule_block = _rules_fire("Punch " + log_type, employee.name, lambda: _re().punch_context(
			employee.name, log_type, checkin_time, face_result.get("distance"), nearest.get("distance_meter"), timestamp))
		if _rule_block:
			frappe.db.commit()   # keep the rule-run line
			_log_attendance_debug("blocked_by_hr_rule", {**context, "rule_message": _rule_block})
			return _fail(_rule_block, "blocked_by_rule")
		# One Mark In and one Mark Out per employee per day. _attendance_sequence() checks this when the punch starts, but two
		# requests from the same phone can arrive together (a punch still waiting for GPS while the screen was reopened) and
		# both passed it - and the old +-2 minute check - so both were saved. Serialize per employee: end this request's read
		# snapshot (the database runs REPEATABLE READ; nothing has been written yet), lock the employee's row until the insert
		# below commits, then re-check the whole day with a fresh read - a second request waits here, then sees the first punch.
		frappe.db.commit()
		frappe.db.sql("select name from `tabEmployee` where name = %s for update", employee.name)
		shift_pairs = _shift_pairs(employee.name)
		if shift_pairs:
			# shift duty (2 sessions a day / night shift marked out next morning): the fresh read must still allow this punch
			_seq = _attendance_sequence(employee.name, log_type)
			if not _seq[0]:
				frappe.db.rollback()
				_log_attendance_debug("duplicate_checkin_blocked", context)
				return _fail(_seq[2], _seq[1])
		punch_day = getdate(checkin_time)
		duplicate = (not shift_pairs) and (frappe.db.sql(
			"select name from `tabEmployee Checkin` where employee = %s and log_type = %s and time >= %s and time < %s limit 1",
			(employee.name, log_type, f"{punch_day} 00:00:00", f"{add_days(punch_day, 1)} 00:00:00"),
		) or _attendance_sequence(employee.name, log_type)[1] in ("already_marked_in", "already_marked_out"))
		if duplicate:
			frappe.db.rollback()
			_log_attendance_debug("duplicate_checkin_blocked", context)
			return _fail(f"Mark {log_type.title()} is already completed for today.", f"already_marked_{log_type.lower()}")

		try:
			doc = frappe.new_doc("Employee Checkin")
			doc.employee = employee.name
			doc.employee_name = employee.employee_name
			doc.log_type = log_type
			doc.time = checkin_time
			if doc.meta.has_field("device_id"):
				doc.device_id = "JEW HRMS Mobile"
			for fieldname, value in {
				"custom_latitude": latitude,
				"latitude": latitude,
				"custom_longitude": longitude,
				"longitude": longitude,
				"custom_accuracy": accuracy,
				"accuracy": accuracy,
			}.items():
				if value not in (None, "") and doc.meta.has_field(fieldname):
					doc.set(fieldname, value)
			doc.insert(ignore_permissions=True)
			frappe.db.commit()
			context["employee_checkin"] = doc.name
			_log_attendance_debug("employee_checkin_created", context)
		except Exception:
			frappe.db.rollback()
			context["exception"] = traceback.format_exc()
			_log_attendance_debug("employee_checkin_exception", context)
			frappe.log_error(context["exception"], "JEW HRMS mark_attendance Employee Checkin failed")
			return _fail("Unable to create Employee Checkin. Please contact admin.", "employee_checkin_failed")

		# Punch audit: photo / device / IP / clock drift kept for HR review (page "Punch audit").
		# Best effort - it can never block or fail a punch (record_punch swallows its own errors).
		try:
			from jew_hrms_mobile import punch_audit
			punch_audit.record_punch(doc, employee, log_type, image_payload, face_result, geo, accuracy, timestamp, device_id,
											 timings=client_timings, server_ms=(_perf() - _t_start) * 1000, face_ms=_face_ms)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS punch audit hook failed")

		# 10 Dec 2026: an ALLOWED punch whose face is far from this employee's own usual score (e.g. 0.57 for someone who is
		# normally 0.29) is mailed to the Dept Head + HR with the photo - it never blocks
		try:
			_fd = face_result.get("distance")
			if _fd is not None and not _sf:   # with SFace strict the employee was already the best match of all registered faces
				_hist = sorted(flt(x) for x in frappe.db.sql_list("""select face_distance from `tabJEW Punch Audit` where employee = %s
					and face_distance > 0 and ifnull(checkin, '') != %s order by creation desc limit 30""", (employee.name, doc.name)))
				if len(_hist) >= 8:
					_usual = _hist[len(_hist) // 2]
					if flt(_fd) > _usual + FACE_UNUSUAL_GAP:
						_fraud_alert(employee, "face_unusual", "Mark {0} was allowed, but the face match was {1} while this employee is usually about {2:.2f}. "
						             "It may be someone else - please check the photo.".format(log_type.title(), _fd, _usual), refused=False, photo=image_payload,
						             details={"Phone (app id)": device_id, "Site": context.get("nearest_location")})
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS unusual-face alert failed")

		status = _attendance_status_payload(employee)
		policy_result = None
		if log_type == "OUT" and shift_pairs:
			# shift duty: the day the closed shift started on is judged by the hours of all its shifts (no office late / early)
			try:
				policy_result = _shift_after_out(employee, doc, context)
				_log_attendance_debug("attendance_marked", context)
			except Exception:
				frappe.db.rollback()
				context["exception"] = traceback.format_exc()
				_log_attendance_debug("post_checkout_policy_failed", context)
				frappe.log_error(context["exception"], "JEW HRMS shift-duty post-checkout failed")
		if log_type == "IN" and not shift_pairs:
			# Arrived on time although a Late Coming request exists for today -> that request is not needed any more.
			try:
				_auto_cancel_unneeded_late_coming(employee, status.get("in_time") or checkin_time)
			except Exception:
				frappe.log_error(frappe.get_traceback(), "JEW HRMS auto-cancel of unneeded Late Coming failed")
		if log_type == "OUT" and not shift_pairs:
			# Left on time although an Early Going request exists for today -> that request is not needed any more.
			try:
				_auto_cancel_unneeded_late_early(employee, "Early Going", in_time=status.get("in_time"), out_time=status.get("out_time") or checkin_time)
			except Exception:
				frappe.log_error(frappe.get_traceback(), "JEW HRMS auto-cancel of unneeded Early Going failed")
		if log_type == "OUT" and not shift_pairs:
			try:
				policy_result = _evaluate_attendance_policy(employee.name, today(), status.get("in_time"), status.get("out_time"), employee.get("default_shift"))
				# Issue types whose monthly ALLOWANCE (not just the over-limit case) needs a
				# persisted record even when the day itself needed no HR review - otherwise
				# _issue_count never sees the "fine, within allowance" days and the running
				# count can never actually reach the limit that triggers Mark Half Day.
				AUTO_RESOLVED_STATUS = {"Late Coming": "Marked Late Coming", "Early Going": "Marked Early Going", "Late Arrival": "Marked Late Coming"}
				for issue in policy_result.get("issues", []):
					if issue.get("festival_exemption"):
						continue
					issue_type = issue.get("issue_type")
					action = issue.get("action")
					# Marked IN within login grace and OUT within logout grace already makes
					# the day Present regardless of net hours (see _attendance_status_from_policy) -
					# a "Short Hours" issue on that same punctual day is purely the shift's own
					# break-time arithmetic, not the employee falling short, so it must not
					# raise a regularization for HR to review either.
					if issue_type == "Short Hours" and policy_result.get("within_grace_window"):
						continue
					if action == "Warn Only":
						if issue_type in AUTO_RESOLVED_STATUS:
							reg_name = _create_regularization(
								employee.name, today(), issue_type, status.get("in_time"), status.get("out_time"),
								policy_result.get("working_hours"), action, linked_employee_checkin=doc.name,
							)
							if reg_name:
								frappe.db.set_value("JEW Attendance Regularization", reg_name, {
									"status": AUTO_RESOLVED_STATUS[issue_type], "approved_by": "Administrator",
									"remarks": "Auto-resolved: within this month's allowance.",
								}, update_modified=False)
						continue
					if issue_type == "Late Arrival":
						# Allowance exceeded on a day with COMPLETE check-in/out data (nothing
						# missing to investigate) - a pure rule-based deduction, so it applies
						# immediately rather than sitting in HR's Pending queue like Missing
						# Mark In/Out genuinely needs to.
						reg_name = _create_regularization(
							employee.name, today(), issue_type, status.get("in_time"), status.get("out_time"),
							policy_result.get("working_hours"), action, linked_employee_checkin=doc.name,
						)
						if reg_name:
							reg_doc = frappe.get_doc("JEW Attendance Regularization", reg_name)
							reg_doc.status = "Marked Half Day"
							reg_doc.approved_by = "Administrator"
							reg_doc.remarks = "Auto-applied: {0}th late arrival this month (more than {1} min after shift start).".format(issue.get("count"), cint(_hr_rule("late.arrival_grace", LATE_ARRIVAL_GRACE_MINUTES, employee.name)))
							reg_doc.save(ignore_permissions=True)
							_sync_attendance_for_regularization_decision(reg_doc, "Half Day", False, False)
						continue
					_create_regularization(
						employee.name, today(), issue_type, status.get("in_time"), status.get("out_time"),
						policy_result.get("working_hours"), action, linked_employee_checkin=doc.name,
					)
			except Exception:
				# The Employee Checkin is already committed above, so a failure while raising/
				# resolving policy regularizations must NEVER turn a successful check-out into an
				# error for the employee (the app would stay on the verify screen and keep
				# offering Mark Out). Log it for admin and carry on; _ensure_attendance below and
				# the nightly process_missing_attendance still reconcile the day.
				frappe.db.rollback()
				context["exception"] = traceback.format_exc()
				_log_attendance_debug("post_checkout_policy_failed", context)
				frappe.log_error(context["exception"], "JEW HRMS post-checkout policy failed")
			# Auto-mark Attendance for the completed day (Present / Half Day per policy).
			# Best-effort: any failure here must never block the checkout itself.
			try:
				context["attendance_result"] = _ensure_attendance(
					employee.name, today(), status.get("in_time"), status.get("out_time"),
					policy_result, employee.get("default_shift"))
				_log_attendance_debug("attendance_marked", context)
			except Exception:
				context["attendance_result"] = {"skipped": "error"}
		message = "Marked In successfully." if log_type == "IN" else "Marked Out successfully."
		return _ok({"employee_checkin": doc.name, "log_type": log_type, "time": doc.time, "face": face_result, "geofence": geo, "policy_result": policy_result, "attendance": context.get("attendance_result"), "attendance_status": status, **status}, message, "success")
	except Exception:
		frappe.db.rollback()
		context["exception"] = traceback.format_exc()
		_log_attendance_debug("mark_attendance_exception", context)
		frappe.log_error(context["exception"], "JEW HRMS mark_attendance failed")
		return _fail("Unable to create Employee Checkin. Please contact admin.", "employee_checkin_failed")


@frappe.whitelist()
def get_attendance_history(from_date=None, to_date=None, limit=500, employee=None):
	# 16 Dec 2026: `employee` = the person picked in the attendance calendar (Dept Head team / HR / view-only staff list), so the
	# check-in list under the calendar shows THAT person, not the logged-in user
	own = _get_current_employee() if not employee else _get_employee_for_user()
	if employee and not (own and own.name == employee):
		if not frappe.db.exists("Employee", employee):
			return _fail("Employee not found.", "not_found")
		if not (_can_view_attendance_of(employee) or employee in _attendance_viewer_ids()):
			return _fail("You do not have permission to view this employee's attendance.", "permission_denied")
		employee = frappe.get_doc("Employee", employee)
	else:
		employee = own or _get_current_employee()
	to_date = getdate(to_date or today())
	# Default to the CURRENT MONTH (1st → today) when no explicit range is given;
	# the mobile app passes an explicit from/to when the user picks a period.
	from_date = getdate(from_date) if from_date else to_date.replace(day=1)
	checkins = frappe.get_list(
		"Employee Checkin",
		filters={"employee": employee.name, "time": ["between", [f"{from_date} 00:00:00", f"{to_date} 23:59:59"]]},
		fields=["name", "time", "log_type"],
		order_by="time desc",
		limit_page_length=int(limit or 500),
		ignore_permissions=True,
	)
	attendance = frappe.get_list(
		"Attendance",
		filters={"employee": employee.name, "attendance_date": ["between", [from_date, to_date]]},
		fields=["name", "attendance_date", "status", "working_hours", "shift", "late_entry", "early_exit", "in_time", "out_time"],
		order_by="attendance_date desc",
		ignore_permissions=True,
	)
	# Show the REAL time between IN and OUT (lunch / break is NOT cut from what the employee sees: 9:00 -> 18:04 = 9h 4m).
	# Attendance.working_hours (net of the shift's break) stays untouched for the Full / Half Day rules; the net value is
	# still sent as working_hours_net.
	shift_emp = bool(_shift_pairs(employee.name))   # shift duty: IN -> OUT can hold a break between two shifts, show the worked hours
	for a in attendance:
		a["working_hours_net"] = a.get("working_hours")
		try:
			if shift_emp and a.get("working_hours"):
				a["working_hours"] = _hm_label(round(flt(a["working_hours"]) * 60))
			elif a.get("in_time") and a.get("out_time"):
				t1 = get_datetime(a["in_time"]).replace(second=0, microsecond=0)
				t2 = get_datetime(a["out_time"]).replace(second=0, microsecond=0)
				mins = int((t2 - t1).total_seconds() // 60)
				if mins > 0:
					a["working_hours"] = "{0}h {1}m".format(mins // 60, mins % 60)
		except Exception:
			pass
	# A day marked Present/Half Day/Absent via a regularization decision looks
	# identical to a normal day otherwise - attach the ORIGINAL issue (Missing Mark
	# Out, Late Coming, ...) so the app can show e.g. "Present (Missing Mark Out)"
	# instead of a plain "Present" that hides what actually happened that day.
	att_names = [a["name"] for a in attendance if a.get("name")]
	issue_by_attendance = {}
	if att_names:
		regs = frappe.get_all(
			"JEW Attendance Regularization",
			filters={"linked_attendance": ["in", att_names]},
			fields=["linked_attendance", "issue_type"],
		)
		issue_by_attendance = {r.linked_attendance: r.issue_type for r in regs}
	for a in attendance:
		a["regularization_issue_type"] = issue_by_attendance.get(a.get("name"))
	return _ok({"checkins": checkins, "attendance": attendance})


@frappe.whitelist()
def get_staff_requests(days=60):
	"""16 Dec 2026 - 'Staff requests' for a supervisor with a view-only staff list (site_config jew_attendance_viewers): his
	staff's Leave, On Duty, Regularization (raised by the employee) and Late / Early requests of the last `days` days plus
	everything still pending - type, dates, reason, status, whose approval it waits for and the approver's remark. View only."""
	_require_login()
	ids = sorted(_attendance_viewer_ids())
	if not ids:
		return _fail("You do not have permission.", "permission_denied")
	days = min(max(cint(days) or 60, 1), 180)
	since = add_days(today(), -days)
	emps = {e.name: e for e in frappe.get_all("Employee", filters={"name": ["in", ids]}, fields=["name", "employee_name", "designation"])}
	docs = {}

	def edoc(emp):
		if emp not in docs:
			docs[emp] = frappe.get_doc("Employee", emp)
		return docs[emp]

	def dmy(v):
		return _fmt_dmy(v) if v else ""

	def norm(text, docstatus=0):
		t = str(text or "").strip().lower()
		if cint(docstatus) == 2 or t.startswith(("cancel", "cancelled")):
			return "Cancelled"
		if t.startswith("reject"):
			return "Rejected"
		if t.startswith("pending") or t in ("", "open", "draft"):
			return "Pending"
		return "Approved"

	out = []

	def add(kind, label, r, sub, frm, to, n_days, time_, status, raw, reason, note, doctype):
		import re as _re
		e = emps.get(r.employee) or frappe._dict()
		hm = _re.search(r"(\d{1,2}:\d{2})", str(time_ or ""))
		time_ = hm.group(1) if hm else ""
		row = {"kind": kind, "type_label": label, "name": r.name, "employee": r.employee, "employee_name": e.employee_name or r.get("employee_name") or r.employee,
			"designation": e.designation or "", "sub": sub or "", "from": dmy(frm), "to": dmy(to) if to and str(to) != str(frm) else "",
			"days": flt(n_days) or None, "time": str(time_ or "")[:5], "status": status, "state": status.lower(), "decision": raw if raw and raw != status else "",
			"reason": " ".join(str(reason or "").split())[:300], "note": " ".join(str(note or "").split())[:300], "applied_on": dmy(getdate(r.creation)),
			"sort": str(r.creation), "pending_with": ""}
		if status == "Pending":
			row["pending_with"] = _pending_with_text(doctype, r, edoc(r.employee))
		out.append(row)

	la = frappe.get_meta("Leave Application")
	lf = ["name", "employee", "employee_name", "leave_type", "from_date", "to_date", "total_leave_days", "half_day", "status", "docstatus", "description", "creation"]
	lf += [f for f in ("jew_hrms_approval_status", "reject_reason", "dept_head_approval_remarks", "md_approval_remarks", "hr_approval_remarks") if la.has_field(f)]
	for r in frappe.get_all("Leave Application", filters={"employee": ["in", ids]}, or_filters={"to_date": [">=", since], "docstatus": 0}, fields=lf,
	                        order_by="creation desc", limit_page_length=500):
		raw = r.get("jew_hrms_approval_status") or r.status
		st = "Cancelled" if (cint(r.docstatus) == 2 or str(r.status) == "Cancelled") else norm(raw, r.docstatus)
		note = r.get("reject_reason") or " · ".join(x for x in (r.get("dept_head_approval_remarks"), r.get("md_approval_remarks"), r.get("hr_approval_remarks")) if x)
		add("leave", "Leave", r, r.leave_type, r.from_date, r.to_date, r.total_leave_days, None, st, raw, r.description, note, "Leave Application")
	for r in frappe.get_all("Attendance Request", filters={"employee": ["in", ids]}, or_filters={"to_date": [">=", since], "docstatus": 0},
	                        fields=["name", "employee", "employee_name", "from_date", "to_date", "half_day", "reason", "explanation", "jew_od_status", "jew_od_remarks", "docstatus", "creation"],
	                        order_by="creation desc", limit_page_length=300):
		st = "Approved" if cint(r.docstatus) == 1 else norm(r.jew_od_status, r.docstatus)
		add("on_duty", "On Duty", r, r.reason or "On Duty", r.from_date, r.to_date, 0.5 if cint(r.half_day) else None, None, st, r.jew_od_status, r.explanation, r.jew_od_remarks, "Attendance Request")
	try:
		from jew_hrms_mobile.jew_hrms_mobile.doctype.jew_attendance_regularization.jew_attendance_regularization import SELF_SERVICE_ISSUE_TYPES
		types = list(SELF_SERVICE_ISSUE_TYPES)
	except Exception:
		types = []
	if types:
		for r in frappe.get_all("JEW Attendance Regularization", filters={"employee": ["in", ids], "issue_type": ["in", types], "requested_by": ["!=", "Administrator"]},
		                        or_filters={"attendance_date": [">=", since], "status": "Pending"},
		                        fields=["name", "employee", "attendance_date", "issue_type", "in_time", "out_time", "status", "remarks", "creation"],
		                        order_by="creation desc", limit_page_length=300):
			st = norm(r.status)
			add("regularization", "Regularization", r, r.issue_type, r.attendance_date, None, None, (r.in_time or r.out_time), st, r.status, r.remarks, "", "JEW Attendance Regularization")
	for r in frappe.get_all("JEW Late Early Application", filters={"employee": ["in", ids]}, or_filters={"application_date": [">=", since], "status": ["in", ["Pending", "Pending HR"]]},
	                        fields=["name", "employee", "employee_name", "application_type", "application_date", "expected_time", "reason", "status", "remarks", "creation"],
	                        order_by="creation desc", limit_page_length=300):
		add("late_early", "Late / Early", r, r.application_type, r.application_date, None, None, r.expected_time, norm(r.status), r.status, r.reason, r.remarks, "JEW Late Early Application")
	out.sort(key=lambda x: x["sort"], reverse=True)
	for x in out:
		x.pop("sort", None)
	counts = {k: sum(1 for x in out if x["state"] == k) for k in ("pending", "approved", "rejected", "cancelled")}
	return _ok({"requests": out, "counts": counts, "staff_count": len(ids), "days": days})


_CAL_ATT_STATUS = {"Present": "present", "Work From Home": "present", "Half Day": "half_day", "Absent": "absent", "On Leave": "leave"}
_CAL_STATUS_LABEL = {
	"present": "Present", "absent": "Absent", "half_day": "Half Day", "leave": "On Leave", "holiday": "Holiday / Weekly off",
	"pending": "Checked in - Mark Out missing", "no_record": "No attendance record", "future": "", "before_joining": "Before joining",
}


@frappe.whitelist()
def get_attendance_calendar(employee=None, month=None):
	"""Day-by-day attendance of ONE employee for ONE month, for the mobile app's calendar view.
	  - no `employee`  -> the logged-in employee's own calendar;
	  - `employee`     -> that employee, allowed for their own record, for a department head (own team) and for HR/Admin.
	Per day: present (green) / absent (red) / half_day (yellow) / leave / holiday / pending (checked in, no Mark Out) /
	no_record (nothing recorded - NOT assumed absent, many staff are tracked elsewhere) / future / before_joining.
	An Attendance document always wins; otherwise Holiday List, approved Leave and Employee Checkin decide."""
	_require_login()
	from frappe.utils import add_days as _add_days, get_last_day as _last_day
	from jew_hrms_mobile.jew_hrms_mobile.report.attendance_based_salary_sheet import attendance_based_salary_sheet as _abs
	own = _get_employee_for_user()
	if employee:
		if not frappe.db.exists("Employee", employee):
			return _fail("Employee not found.", "not_found")
		if not (_can_view_attendance_of(employee) or employee in _attendance_viewer_ids()):   # viewer: see only (can_change stays off)
			return _fail("You do not have permission to view this employee's attendance.", "permission_denied")
		emp = frappe.get_doc("Employee", employee)
	else:
		if not own:
			return _fail("Employee not linked to current user.", "employee_not_linked")
		emp = own
	cur = getdate(today())
	try:
		first = getdate(str(month)[:7] + "-01") if month else cur.replace(day=1)
	except Exception:
		first = cur.replace(day=1)
	last = _last_day(first)

	manual_ready = _manual_att_fields_ready()
	att_fields = ["name", "attendance_date", "status", "working_hours", "in_time", "out_time", "late_entry", "early_exit", "leave_type", "shift", "docstatus"]
	if manual_ready:
		att_fields += list(_MANUAL_ATT_FIELDS)
	att = {}
	for r in frappe.get_all(
		"Attendance",
		filters={"employee": emp.name, "attendance_date": ["between", [first, last]], "docstatus": ["<", 2]},
		fields=att_fields,
		order_by="docstatus asc, modified desc",
	):
		att.setdefault(getdate(r.attendance_date), r)
	issue_by_att = {}
	if att:
		for g in frappe.get_all(
			"JEW Attendance Regularization",
			filters={"linked_attendance": ["in", [a.name for a in att.values()]]},
			fields=["linked_attendance", "issue_type"],
		):
			issue_by_att[g.linked_attendance] = g.issue_type
	punches = {}
	for c in frappe.get_all(
		"Employee Checkin",
		filters={"employee": emp.name, "time": ["between", [str(first) + " 00:00:00", str(last) + " 23:59:59"]]},
		fields=["time", "log_type"], order_by="time asc",
	):
		d = getdate(c.time)
		slot = punches.setdefault(d, {"in": None, "out": None})
		if c.log_type == "IN" and not slot["in"]:
			slot["in"] = c.time
		elif c.log_type == "OUT":
			slot["out"] = c.time
	leave_days = {}
	for lv in frappe.get_all(
		"Leave Application",
		filters={"employee": emp.name, "docstatus": 1, "status": "Approved", "from_date": ["<=", last], "to_date": [">=", first]},
		fields=["from_date", "to_date", "leave_type", "half_day", "half_day_date"],
	):
		d, end = max(getdate(lv.from_date), first), min(getdate(lv.to_date), last)
		while d <= end:
			half = bool(lv.half_day) and lv.half_day_date and getdate(lv.half_day_date) == d
			leave_days[d] = {"leave_type": lv.leave_type, "half": half}
			d = _add_days(d, 1)
	try:
		holidays = _abs._get_employee_holidays_in_range(emp.name, emp.get("company"), emp.get("holiday_list"), first, last, {})
	except Exception:
		holidays = set()
	doj = getdate(emp.date_of_joining) if emp.get("date_of_joining") else None
	# who may change a day's attendance (Department Head of this employee / HR / Admin - never one's own record)
	can_change = bool(manual_ready and not (own and own.name == emp.name) and _can_view_attendance_of(emp.name))
	window_start = _manual_att_window_start(cur)
	locked = _salary_locked_ranges(emp.name, first, last) if can_change else []

	def hm(value):
		return get_datetime(value).strftime("%H:%M") if value else None

	def hours_label(value):
		try:
			minutes = int(round(float(value or 0) * 60))
		except Exception:
			return None
		return "{0}h {1:02d}m".format(minutes // 60, minutes % 60) if minutes > 0 else None

	shift_emp = bool(_shift_pairs(emp.name))

	def worked_label(a, p):
		# Show the real time between IN and OUT (what the employee sees: 10:00 -> 18:02 = 8h 02m). The break deduction stays inside
		# Attendance.working_hours for the Full/Half Day rules; it is just not what the calendar shows as "Worked".
		if shift_emp and a.working_hours:
			return hours_label(a.working_hours)   # shift duty: first IN -> last OUT can hold the break between two shifts
		try:
			t_in = a.in_time or (p["in"] if p else None)
			t_out = a.out_time or (p["out"] if p else None)
			if t_in and t_out:
				a1, b1 = get_datetime(t_in).replace(second=0, microsecond=0), get_datetime(t_out).replace(second=0, microsecond=0)
				minutes = int((b1 - a1).total_seconds() // 60)
				if minutes > 0:
					return "{0}h {1:02d}m".format(minutes // 60, minutes % 60)
		except Exception:
			pass
		return hours_label(a.working_hours)

	days, counts = [], {"present": 0, "absent": 0, "half_day": 0, "leave": 0, "holiday": 0, "pending": 0, "no_record": 0}
	d = first
	while d <= last:
		row = {"date": str(d), "status": "future", "in": None, "out": None, "hours": None, "late": 0, "early": 0, "issue": None, "leave_type": None, "shift": None, "manual": None, "actions": []}
		a, p, lv = att.get(d), punches.get(d), leave_days.get(d)
		if doj and d < doj:
			row["status"] = "before_joining"
		elif a:
			row["status"] = _CAL_ATT_STATUS.get(a.status, "present")
			row.update({
				"in": hm(a.in_time) or (hm(p["in"]) if p else None), "out": hm(a.out_time) or (hm(p["out"]) if p else None),
				"hours": worked_label(a, p), "late": int(a.late_entry or 0), "early": int(a.early_exit or 0),
				"issue": issue_by_att.get(a.name), "leave_type": a.leave_type, "shift": a.shift,
			})
			if manual_ready and a.get("jew_manual_by"):
				row["manual"] = {
					"by": _user_display_name(a.jew_manual_by), "on": str(a.jew_manual_on)[:16] if a.jew_manual_on else None,
					"remark": a.get("jew_manual_remark"), "from": a.get("jew_manual_from_status"),
				}
			if can_change and a.docstatus == 1 and window_start <= d <= cur and not any(s <= d <= e for s, e in locked):
				acts = []
				if a.status in ("Present", "Work From Home"):
					acts = ["Half Day", "Absent"]
				elif a.status == "Half Day":
					acts = ["Present", "Absent"]
				elif a.status == "Absent":
					acts = ["Present", "Half Day"]
				if a.get("jew_manual_by"):
					acts.append("Restore")
				row["actions"] = acts
		elif d in holidays:
			row["status"] = "holiday"
		elif lv:
			row["status"] = "leave"
			row["leave_type"] = lv["leave_type"] + (" (half day)" if lv["half"] else "")
		elif p and p["in"]:
			row["status"] = "pending" if d <= cur else "future"
			row["in"], row["out"] = hm(p["in"]), hm(p["out"])
		elif d <= cur:
			row["status"] = "no_record"
		if row["status"] in ("leave", "holiday") and p:
			row["in"], row["out"] = hm(p["in"]), hm(p["out"])
		# a day with NO attendance record (nothing recorded / checked in only / holiday) can be marked by hand too
		if can_change and not a and not lv and row["status"] in ("holiday", "pending", "no_record") and window_start <= d <= cur \
				and not any(s <= d <= e for s, e in locked):
			row["actions"] = ["Present", "Half Day", "Absent"]
		row["label"] = _CAL_STATUS_LABEL.get(row["status"], "")
		if d <= cur and row["status"] in counts:
			counts[row["status"]] += 1
		days.append(row)
		d = _add_days(d, 1)
	if _np26_on() and _np26_nhd_eligible(emp.name):
		nh = _np26_national_holidays(first, last)
		for r in days:
			if getdate(r["date"]) in nh:
				r["nhd_holiday"] = nh[getdate(r["date"])]
				if r["status"] in ("present", "half_day"):
					r["nhd"] = True
					r["label"] = "National Holiday Duty"
	return _ok({
		"employee": emp.name, "employee_name": emp.get("employee_name") or emp.name, "month": str(first)[:7], "today": str(cur),
		"is_self": bool(own and own.name == emp.name), "can_change": can_change, "two_day_absent": bool(_np26_on() and can_change), "days": days, "summary": counts,
	})


# ---- NP2 / 6J attendance & payroll rules (all of it is OFF unless the site has "jew_np2_6j_rules": 1 in site_config) ----
NP26_POLICY_SHIFT = "NP2-6J Office"
# Site-staff shifts (all sites): a full day's net working hours => Present even when leaving before shift end / the early-going grace.
SITE_HOURS_DONE_SHIFTS = ("NP2-6J Office", "Site Time")
NP26_PROJECTS = ("MPJNM - NP - II", "MPUSIP - 6J")
# The same two projects as Employee.custom_project (HR posting): PROJ-0004 = NP II, PROJ-0003 = 6J Chhatarpur
NP26_HR_PROJECTS = ("PROJ-0004", "PROJ-0003")


def _np26_on():
	return bool(cint(_hr_rule("proj.np26", frappe.conf.get("jew_np2_6j_rules"))))


def _np26_project_employees():
	"""Active employees whose user holds a Site Project permission on NP2 or 6J - unless the employee is POSTED at another
	project (Employee.custom_project set to a project other than NP II / 6J). 10 Dec 2026: an ERP Site Project permission
	(given for data entry) put Kuldeep Raikwar, posted at Satna 7C, in Bharat Jha's regularization / On Duty queue."""
	users = frappe.get_all("User Permission", filters={"allow": "Site Project", "for_value": ["in", list(NP26_PROJECTS)]}, pluck="user")
	if not users:
		return set()
	rows = frappe.get_all("Employee", filters={"status": "Active", "user_id": ["in", sorted(set(users))]}, fields=["name", "custom_project"])
	return {r.name for r in rows if not r.custom_project or r.custom_project in NP26_HR_PROJECTS}


def _np26_project_of(employee):
	uid = frappe.db.get_value("Employee", employee, "user_id")
	if not uid:
		return ""
	return frappe.db.get_value("User Permission", {"user": uid, "allow": "Site Project", "for_value": ["in", list(NP26_PROJECTS)]}, "for_value") or ""


def _np26_is_site_employee(employee):
	return _np26_on() and employee in _np26_project_employees()


def _log_att_mod(employee, emp_doc, day, before, after, remark, notif_status, att_name):
	"""Permanent, append-only audit entry for every manual attendance change (NP2/6J rules)."""
	if not (_np26_on() or frappe.flags.get("att_mod_type") == "Sunday Rule") or not frappe.db.exists("DocType", "JEW Attendance Modification Log"):
		return
	try:
		d = frappe.new_doc("JEW Attendance Modification Log")
		d.employee = employee
		d.employee_name = emp_doc.get("employee_name") or employee
		d.project = _np26_project_of(employee)
		d.attendance_date = day
		d.previous_status = before
		d.new_status = after
		d.change_type = frappe.flags.get("att_mod_type") or ("Restore" if after == before else "Single Change")
		d.modified_by_user = frappe.session.user
		d.modified_by_name = _user_display_name(frappe.session.user)
		d.modified_on = now_datetime()
		d.remarks = remark
		d.notification_status = notif_status
		d.attendance = att_name
		d.insert(ignore_permissions=True)
		frappe.db.commit()
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS attendance modification log failed")


# ---- NP2 Tikamgarh special categories: National Holiday Duty (NHD) + 2x pay (flag-gated like the rest of the NP2/6J rules) ----
NHD_KEYWORDS = ("pump operator", "valveman", "valve man", "guard", "dosing operator", "water supply")
NHD_COMPONENT = "National Holiday Duty Payment - NP2 Tikamgarh"
NP2_PROJECT = "MPJNM - NP - II"


def _np26_national_holidays(from_date, to_date):
	"""{date: description} of the declared (active) National Holidays in the range - kept apart from Sundays / other holidays."""
	if not frappe.db.exists("DocType", "JEW National Holiday"):
		return {}
	rows = frappe.get_all("JEW National Holiday", filters={"is_active": 1, "holiday_date": ["between", [from_date, to_date]]}, fields=["holiday_date", "description"])
	return {getdate(r.holiday_date): r.description for r in rows}


def _np26_nhd_eligible(employee):
	"""NP2 project + Tikamgarh site + one of the 5 categories (Pump Operator / Valveman / Guard / Dosing Operator / Water Supply)."""
	if not _np26_on():
		return False
	e = frappe.db.get_value("Employee", employee, ["status", "designation", "branch", "user_id"], as_dict=True)
	if not e or e.status != "Active" or not e.user_id:
		return False
	if not any(k in str(e.designation or "").lower() for k in NHD_KEYWORDS):
		return False
	if not frappe.db.exists("User Permission", {"user": e.user_id, "allow": "Site Project", "for_value": NP2_PROJECT}):
		return False
	if (e.branch or "") == "Tikamgarh":
		return True
	towns = frappe.get_all("Town At Project", filters={"town_name": "Tikamgarh"}, pluck="name")
	return bool(towns and frappe.db.exists("User Permission", {"user": e.user_id, "allow": "Town At Project", "for_value": ["in", towns]}))


def _np26_nhd_duty(employee, from_date, to_date):
	"""[(date, weight, holiday name)] - an eligible employee's duty on National Holidays (Present = 1, Half Day = 0.5)."""
	if not _np26_nhd_eligible(employee):
		return []
	hol = _np26_national_holidays(from_date, to_date)
	if not hol:
		return []
	rows = frappe.get_all("Attendance", filters={"employee": employee, "docstatus": 1, "attendance_date": ["in", list(hol)], "status": ["in", ["Present", "Half Day", "Work From Home"]]}, fields=["attendance_date", "status"])
	return sorted((getdate(r.attendance_date), 0.5 if r.status == "Half Day" else 1.0, hol[getdate(r.attendance_date)]) for r in rows)


def _np26_nhd_amount(employee, from_date, to_date, daily_salary):
	"""2x compensation for the day = the normal day's pay (a holiday is already a paid day in the monthly salary) + ONE more day's pay.
	The separate payroll component therefore carries the additional 1 x daily salary per duty."""
	duty = _np26_nhd_duty(employee, from_date, to_date)
	days = sum(w for _d, w, _n in duty)
	return duty, days, round(flt(daily_salary) * days, 2)


def np26_flag_nhd(doc, method=None):
	"""Attendance on_submit: tag attendance of an eligible employee on a National Holiday as National Holiday Duty."""
	try:
		if not _np26_on() or doc.status not in ("Present", "Half Day", "Work From Home"):
			return
		d = getdate(doc.attendance_date)
		if d in _np26_national_holidays(d, d) and _np26_nhd_eligible(doc.employee) and frappe.get_meta("Attendance").has_field("jew_nhd"):
			frappe.db.set_value("Attendance", doc.name, "jew_nhd", 1, update_modified=False)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS NHD flag failed")


def _np26_add_nhd_to_slip(slip_name, employee, from_date, to_date, sim, working_days):
	"""Add the separate "National Holiday Duty Payment" earning (+ a readable breakdown) to a freshly built Salary Slip."""
	daily = (sum(flt(sim["earnings"].get(c, 0)) for c in ("Basic", "House Rent Allowance", "Special Allowance")) / working_days) if working_days else 0
	duty, days, pay = _np26_nhd_amount(employee, from_date, to_date, daily)
	if not pay:
		return 0
	comp = frappe.get_doc("Salary Component", NHD_COMPONENT)
	row = frappe.get_doc({"doctype": "Salary Detail", "parent": slip_name, "parenttype": "Salary Slip", "parentfield": "earnings", "salary_component": NHD_COMPONENT, "abbr": comp.salary_component_abbr, "amount": pay, "default_amount": pay, "idx": 50})
	row.name = frappe.generate_hash(length=10)
	row.creation = row.modified = now_datetime()
	row.owner = row.modified_by = frappe.session.user
	row.db_insert()
	vals = frappe.db.get_value("Salary Slip", slip_name, ["gross_pay", "net_pay"], as_dict=True)
	upd = {"gross_pay": flt(vals.gross_pay) + pay, "net_pay": flt(vals.net_pay) + pay, "rounded_total": round(flt(vals.net_pay) + pay)}
	if frappe.get_meta("Salary Slip").has_field("jew_nhd_details"):
		upd["jew_nhd_details"] = ("National Holiday Duty - NP2 Tikamgarh | Dates: {0} | Duties: {1} | Applicable daily salary: Rs {2:,.2f} | Rate: 2x (day total) | "
			"Holiday duty compensation: Rs {3:,.2f} = normal day pay Rs {4:,.2f} (already in salary) + additional Rs {5:,.2f} (this component)").format(
			", ".join(formatdate(d, "dd-MMM-yyyy") + " (" + n + ")" for d, _w, n in duty), days, daily, 2 * daily * days, daily * days, pay)
	frappe.db.set_value("Salary Slip", slip_name, upd, update_modified=False)
	return pay


# ---- Sunday attendance rule: every Sunday = Present by default (even without duty); 4 consecutive "absent" Sundays -> all 4 Absent.
# OFF unless the site has "jew_sunday_default_present": 1 in site_config. Scope: app users (login + attendance in the last 60 days).
# ---- Site staff get the "Sunday = working day" holiday list automatically. OFF unless site_config has "jew_site_sunday_holiday_list" = <Holiday List name>.
# Applies to Active employees on a site shift (Site Time / NP2-6J Office): Holiday List Assignment (from jew_sunday_rule_from) + Employee.holiday_list.
SITE_SUNDAY_SHIFTS = ("Site Time", "NP2-6J Office")


def _site_sunday_assign(employee):
	hl = frappe.conf.get("jew_site_sunday_holiday_list")
	if not hl or not employee:
		return False
	emp = frappe.db.get_value("Employee", employee, ["status", "default_shift", "holiday_list"], as_dict=True)
	if not emp or emp.status != "Active" or emp.default_shift not in SITE_SUNDAY_SHIFTS:
		return False
	if not frappe.db.exists("Holiday List Assignment", {"assigned_to": employee, "holiday_list": hl, "docstatus": 1}):
		d = frappe.get_doc({"doctype": "Holiday List Assignment", "applicable_for": "Employee", "assigned_to": employee, "holiday_list": hl,
		                    "from_date": _hr_rule("sun.from", frappe.conf.get("jew_sunday_rule_from")) or "2026-11-22"})
		d.insert(ignore_permissions=True)
		d.submit()
	if emp.holiday_list != hl:
		frappe.db.set_value("Employee", employee, "holiday_list", hl, update_modified=False)
	return True


def site_sunday_assign_on_update(doc, method=None):
	"""Employee on_update: a (new) site employee gets the site Sunday holiday list at once. Never blocks saving the employee."""
	try:
		_site_sunday_assign(doc.name)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS site Sunday holiday list auto-assign failed")


def run_site_sunday_assign_missing():
	"""Daily safety net (covers shifts set by bulk update, which skips the Employee hook)."""
	hl = frappe.conf.get("jew_site_sunday_holiday_list")
	if not hl:
		return {"skipped": "off"}
	done = 0
	for e in frappe.get_all("Employee", filters={"status": "Active", "default_shift": ["in", list(SITE_SUNDAY_SHIFTS)]}, pluck="name"):
		try:
			if not frappe.db.exists("Holiday List Assignment", {"assigned_to": e, "holiday_list": hl, "docstatus": 1}) or frappe.db.get_value("Employee", e, "holiday_list") != hl:
				if _site_sunday_assign(e):
					done += 1
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS site Sunday holiday list daily assign failed")
	frappe.db.commit()
	return {"assigned": done}


def _sunday_rule_on():
	return bool(cint(_hr_rule("sun.default", frappe.conf.get("jew_sunday_default_present"))))


def _sunday_scope():
	emps = frappe.get_all("Employee", filters={"status": "Active", "user_id": ["is", "set"]}, fields=["name", "company", "date_of_joining"])
	if not emps:
		return []
	used = set(frappe.get_all("Attendance", filters={"docstatus": 1, "attendance_date": [">=", add_days(today(), -60)], "employee": ["in", [e.name for e in emps]]}, pluck="employee"))
	return [e for e in emps if e.name in used]


def _past_sundays(days_back=14):
	t = getdate(today())
	frm = getdate(_hr_rule("sun.from", frappe.conf.get("jew_sunday_rule_from")) or "2000-01-01")   # the rule only covers Sundays from this date on (never rewrites history)
	return [add_days(t, -i) for i in range(1, days_back + 1) if add_days(t, -i).weekday() == 6 and add_days(t, -i) >= frm]


def run_sunday_default_present(days_back=None):
	"""Daily: for every past Sunday (never today - a punch may still come) give each in-scope employee a Present attendance
	if the day has none (no attendance, no approved leave, not before joining). Idempotent."""
	if not _sunday_rule_on():
		return {"skipped": "rule off"}
	has_flag = frappe.get_meta("Attendance").has_field("jew_sunday_auto")
	made = 0
	scope = _sunday_scope()
	for d in _past_sundays(cint(days_back) or cint(_hr_rule("sun.lookback", 14)) or 14):
		for e in scope:
			if e.date_of_joining and getdate(e.date_of_joining) > d:
				continue
			if frappe.db.exists("Attendance", {"employee": e.name, "attendance_date": d, "docstatus": ["<", 2]}):
				continue
			if frappe.db.exists("Leave Application", {"employee": e.name, "docstatus": 1, "from_date": ["<=", d], "to_date": [">=", d]}):
				continue
			try:
				a = frappe.new_doc("Attendance")
				a.employee = e.name
				a.company = e.company
				a.attendance_date = d
				a.status = "Present"
				if has_flag:
					a.jew_sunday_auto = 1
				a.insert(ignore_permissions=True)
				a.submit()
				made += 1
			except Exception:
				frappe.log_error(frappe.get_traceback(), "JEW HRMS Sunday default Present failed")
	frappe.db.commit()
	return {"created": made}


def run_sunday_four_absent_rule():
	"""Daily: a Sunday counts as 'absent' when it is only the automatic Sunday record AND the Saturday or the Monday around it
	is Absent. Four consecutive such Sundays (Monday already over) -> all four Sundays are marked Absent (audit log + notice)."""
	if not _sunday_rule_on():
		return {"skipped": "rule off"}
	t = getdate(today())
	suns = sorted(d for d in _past_sundays(60) if add_days(d, 1) < t)[-4:]
	if len(suns) < 4 or any((suns[i + 1] - suns[i]).days != 7 for i in range(3)):
		return {"skipped": "need 4 consecutive finished Sundays"}
	done = []
	for e in _sunday_scope():
		rows = {}
		ok = True
		for s in suns:
			a = frappe.db.get_value("Attendance", {"employee": e.name, "attendance_date": s, "docstatus": 1}, ["name", "status", "jew_sunday_auto"], as_dict=True)
			if not a or not a.jew_sunday_auto:
				ok = False
				break
			around = frappe.get_all("Attendance", filters={"employee": e.name, "docstatus": 1, "attendance_date": ["in", [add_days(s, -1), add_days(s, 1)]], "status": "Absent"}, pluck="name")
			# "both" (default, safe): Saturday AND Monday absent; "any": Saturday OR Monday absent (flags far more people)
			if len(around) < (1 if str(_hr_rule("sun.mode", frappe.conf.get("jew_sunday_absent_mode")) or "").lower() == "any" else 2):
				ok = False
				break
			rows[s] = a
		if not ok:
			continue
		changed = [s for s in suns if rows[s].status != "Absent"]
		if not changed:
			continue
		frappe.flags.att_mod_type = "Sunday Rule"
		try:
			emp_doc = frappe.get_doc("Employee", e.name)
			for s in changed:
				frappe.db.set_value("Attendance", rows[s].name, "status", "Absent", update_modified=False)
				_log_att_mod(e.name, emp_doc, s, "Present", "Absent", "Absent on 4 consecutive Sundays (Sunday rule)", "Sent", rows[s].name)
			_safe_insert_notification(e.name, "Sunday attendance changed", "Your Sunday attendance for {0} was changed from Present to Absent: absent on 4 consecutive Sundays (Sunday rule).".format(", ".join(formatdate(s, "dd-MMM") for s in changed)), "Warning", "Attendance", rows[changed[0]].name)
			done.append((e.name, [str(s) for s in changed]))
		finally:
			frappe.flags.att_mod_type = None
	frappe.db.commit()
	return {"employees": done}



def _attendance_view_all(user=None):
	"""Who may see EVERY employee's attendance calendar: the MD / owner (JEW HRMS Owner), HR (JEW HRMS HR) and plain
	System Managers. Everybody else - including a Department Head who also holds the JEW HRMS Admin / System Manager
	role - only sees their own team (+ their own record)."""
	u = user or frappe.session.user
	roles = _roles(u)
	if u == "Administrator" or "JEW HRMS Owner" in roles or "JEW HRMS HR" in roles:
		return True
	# A plain System Manager (IT / admin) sees everyone - but a System Manager who is ALSO somebody's
	# Department Head (e.g. Ajay Mishra) is treated as a Department Head: own team only.
	return bool("System Manager" in roles and not _is_any_dept_head(u))


def _attendance_team_names(user=None):
	"""Names of the active employees a Department Head covers in the attendance calendar: everyone whose Department
	Head he is AND, level by level, the teams of the Department Heads who report to him (Bharat Jha -> Pawan Kumar
	Prajapati -> Pawan's team). Loops are cut (every person is visited once) and the depth is capped."""
	u = user or frappe.session.user
	emails = {str(u).lower(), str(frappe.db.get_value("User", u, "email") or u).lower()}
	seen_emails, names = set(emails), set()
	frontier = set(emails)
	for _ in range(6):
		if not frontier:
			break
		rows = frappe.get_all(
			"Employee", filters={"status": "Active", "custom_dept_head_email": ["in", sorted(frontier)]},
			fields=["name", "user_id", "company_email"])
		frontier = set()
		for r in rows:
			if r.name in names:
				continue
			names.add(r.name)
			for em in (r.user_id, r.company_email):
				if em and str(em).lower() not in seen_emails:
					seen_emails.add(str(em).lower())
					frontier.add(str(em).lower())
	# NP2/6J rules: named attendance editors (Bharat Jha) cover the whole NP2 + 6J project, not just their team tree
	if _np26_on() and str(u).lower() in {str(x).lower() for x in (_hr_rule("appr.project_editors", frappe.conf.get("jew_project_attendance_editors")) or [])}:
		names |= _np26_project_employees()
	return names


def _attendance_viewer_ids(user=None):
	"""16 Dec 2026: view-only staff lists. site_config "jew_attendance_viewers" = {"user@email": ["HR-EMP-...", ...]} - that
	user may SEE these employees' attendance calendar (no change buttons), pick them in the app and see their punches in
	Punch audit. Nothing else: no approvals, no attendance changes (_can_view_attendance_of is NOT widened). Empty set = none."""
	u = user or frappe.session.user
	conf = frappe.conf.get("jew_attendance_viewers") or {}
	if not u or u == "Guest" or not isinstance(conf, dict) or not conf:
		return set()
	emails = {str(u).strip().lower(), str(frappe.db.get_value("User", u, "email") or u).strip().lower()}
	out = set()
	for k, v in conf.items():
		if str(k).strip().lower() in emails:
			out.update(str(x).strip() for x in (v if isinstance(v, (list, tuple)) else [v]) if x)
	return out


def _can_view_attendance_of(employee, user=None):
	"""May `user` see (and, as a Department Head / HR / MD, change) this employee's attendance calendar?"""
	u = user or frappe.session.user
	if _attendance_view_all(u):
		return True
	own = _get_employee_for_user(u)
	if own and own.name == employee:
		return True
	if _is_any_dept_head(u):
		try:
			return employee in _attendance_team_names(u)
		except Exception:
			return False
	return False


_MANUAL_ATT_FIELDS = ("jew_manual_by", "jew_manual_on", "jew_manual_from_status", "jew_manual_remark")


def _manual_att_fields_ready():
	"""The 4 audit fields on Attendance exist on this site (created once on jewipl)."""
	try:
		meta = frappe.get_meta("Attendance")
		return all(meta.has_field(f) for f in _MANUAL_ATT_FIELDS)
	except Exception:
		return False


def _manual_att_window_start(cur):
	"""Attendance can be changed by hand only for the CURRENT and the PREVIOUS calendar month."""
	first_of_month = cur.replace(day=1)
	return first_of_month.replace(year=first_of_month.year - 1, month=12) if first_of_month.month == 1 else first_of_month.replace(month=first_of_month.month - 1)


def _salary_locked_ranges(employee, first, last):
	"""Periods of SUBMITTED Salary Slips of this employee touching [first, last] - attendance inside them is final."""
	try:
		return [(getdate(s.start_date), getdate(s.end_date)) for s in frappe.get_all(
			"Salary Slip", filters={"employee": employee, "docstatus": 1, "start_date": ["<=", last], "end_date": [">=", first]},
			fields=["start_date", "end_date"])]
	except Exception:
		return []


@frappe.whitelist()
def change_employee_attendance(employee=None, date=None, status=None, remark=None):
	"""A Department Head (own team) / HR / MD marks ONE day's attendance of an employee by hand - Present, Half Day or
	Absent - for today or an earlier day, or 'Restore' (undo the manual change). The day may already have an attendance
	(any status except On Leave) or none at all (then an Attendance is created and submitted). A remark (reason) is
	REQUIRED. Rules: never one's own record; not in the future; only this month and last month; not on a day with an
	approved leave; not once a submitted Salary Slip covers the day. The original status, who/when/why are kept on the
	Attendance (+ a timeline comment); the employee and HR get an in-app notification (no e-mail). Payroll and the
	calendar read Attendance, so they follow."""
	_require_login()
	if not _manual_att_fields_ready():
		return _fail("Manual attendance change is not set up on this site.", "setup_incomplete")
	if not employee or not frappe.db.exists("Employee", employee):
		return _fail("Employee not found.", "not_found")
	own = _get_employee_for_user()
	if own and own.name == employee:
		return _fail("You cannot change your own attendance.", "permission_denied")
	if not _can_view_attendance_of(employee):
		return _fail("You do not have permission to change this employee's attendance.", "permission_denied")
	if status not in ("Present", "Half Day", "Absent", "Restore"):
		return _fail("Status must be Present, Half Day, Absent or Restore.", "validation_error")
	remark = (remark or "").strip()
	if not remark:
		return _fail("Please enter a remark (reason) for the change.", "validation_error")
	try:
		day = getdate(date)
	except Exception:
		return _fail("A valid date is required.", "validation_error")
	cur = getdate(today())
	if day > cur:
		return _fail("Attendance cannot be changed for a future date.", "validation_error")
	if day < _manual_att_window_start(cur):
		return _fail("Attendance can be changed only for this month and last month.", "validation_error")
	if any(s <= day <= e for s, e in _salary_locked_ranges(employee, day, day)):
		return _fail("A Salary Slip already covers this date - the attendance can no longer be changed.", "locked")
	emp_doc = frappe.get_doc("Employee", employee)
	name = frappe.db.get_value("Attendance", {"employee": employee, "attendance_date": day, "docstatus": 1}, "name")
	att = frappe.db.get_value("Attendance", name, ["status", *_MANUAL_ATT_FIELDS], as_dict=True) if name else None
	before = att.status if att else "No record"
	was_manual = bool(att and att.jew_manual_by)
	by_name = _user_display_name(frappe.session.user)
	pretty = _fmt_dmy(day)
	emp_name = emp_doc.get("employee_name") or employee

	if status == "Restore":
		if not was_manual:
			return _fail("This attendance has not been changed by hand.", "invalid_status")
		original = att.jew_manual_from_status or "Present"
		att_doc = frappe.get_doc("Attendance", name)
		att_doc.add_comment("Info", "Attendance changed {0} -> {1} (restored) by {2}. Remark: {3}".format(before, original, by_name, remark))
		if original == "No record":
			att_doc.flags.ignore_permissions = True
			att_doc.cancel()   # the day had no attendance before the manual change
		else:
			frappe.db.set_value("Attendance", name, {"status": original, "jew_manual_by": None, "jew_manual_on": None, "jew_manual_from_status": None, "jew_manual_remark": None})
		new_status = original
		msg = "{0}'s attendance for {1} was restored to {2} by {3}. Remark: {4}".format(emp_name, pretty, original, by_name, remark)
	else:
		if before == status:
			return _fail("This day is already marked {0}.".format(status), "invalid_status")
		if before == "On Leave":
			return _fail("This day is an On Leave day - it cannot be changed here.", "invalid_status")
		if att:
			frappe.db.set_value("Attendance", name, {
				"status": status, "jew_manual_by": frappe.session.user, "jew_manual_on": now_datetime(),
				"jew_manual_from_status": att.jew_manual_from_status if was_manual else before, "jew_manual_remark": remark,
			})
			att_doc = frappe.get_doc("Attendance", name)
		else:
			if frappe.db.exists("Leave Application", {"employee": employee, "docstatus": 1, "status": "Approved", "from_date": ["<=", day], "to_date": [">=", day]}):
				return _fail("This employee has an approved leave on this date - attendance cannot be marked here.", "invalid_status")
			if emp_doc.get("date_of_joining") and getdate(emp_doc.date_of_joining) > day:
				return _fail("This date is before the employee's joining date.", "invalid_status")
			att_doc = frappe.new_doc("Attendance")
			att_doc.employee = employee
			if emp_doc.get("company"):
				att_doc.company = emp_doc.company
			att_doc.attendance_date = day
			att_doc.status = status
			punches = frappe.get_all("Employee Checkin", filters={"employee": employee, "time": ["between", [str(day) + " 00:00:00", str(day) + " 23:59:59"]]}, fields=["time", "log_type"], order_by="time asc")
			first_in = next((c.time for c in punches if c.log_type == "IN"), None)
			last_out = next((c.time for c in reversed(punches) if c.log_type == "OUT"), None)
			if first_in and att_doc.meta.has_field("in_time"):
				att_doc.in_time = first_in
			if last_out and att_doc.meta.has_field("out_time"):
				att_doc.out_time = last_out
			att_doc.jew_manual_by = frappe.session.user
			att_doc.jew_manual_on = now_datetime()
			att_doc.jew_manual_from_status = "No record"
			att_doc.jew_manual_remark = remark
			att_doc.flags.ignore_permissions = True
			frappe.db.savepoint("jew_manual_att")
			try:
				att_doc.insert()
				att_doc.submit()
			except Exception as exc:
				frappe.db.rollback(save_point="jew_manual_att")
				return _fail("Attendance could not be marked: {0}".format(frappe.utils.strip_html(str(exc))[:200]), "validation_error")
			name = att_doc.name
		att_doc.add_comment("Info", "Attendance changed {0} -> {1} by {2}. Remark: {3}".format(before, status, by_name, remark))
		new_status = status
		if before == "No record":
			msg = "{0}'s attendance for {1} was marked {2} by {3} (there was no attendance record). Remark: {4}".format(emp_name, pretty, status, by_name, remark)
		else:
			msg = "{0}'s attendance for {1} was changed from {2} to {3} by {4}. Remark: {5}".format(emp_name, pretty, before, status, by_name, remark)
	frappe.db.commit()
	try:
		_safe_insert_notification(employee, "Attendance changed: {0}".format(pretty), msg, "Warning", "Attendance", name)
		recipients = [r for r in [_applicant_email(emp_doc)] + list(_hr_emails() or []) if r and r != frappe.session.user]
		_desk_bell_notify(recipients, att_doc, msg)
		notif_status = "Sent"
	except Exception:
		notif_status = "Failed"
		frappe.log_error(frappe.get_traceback(), "JEW HRMS manual attendance change notification failed")
	_log_att_mod(employee, emp_doc, day, before, new_status, remark, notif_status, name)
	return _ok({"attendance": name, "employee": employee, "date": str(day), "status": new_status}, "Attendance updated")


@frappe.whitelist()
def mark_employee_absent_two_days(employee=None, date=None, remark=None):
	"""Mark an employee Absent for TWO consecutive days (the given date and the next one) - each day goes through the same
	checks, notification and audit logging as a single change; the audit rows are tagged "2 Days Absent"."""
	_require_login()
	try:
		d1 = getdate(date)
	except Exception:
		return _fail("A valid date is required.", "validation_error")
	results = []
	frappe.flags.att_mod_type = "2 Days Absent"
	try:
		for d in (d1, add_days(d1, 1)):
			r = change_employee_attendance(employee=employee, date=str(d), status="Absent", remark=remark)
			results.append({"date": str(d), "ok": bool(r.get("ok")), "message": r.get("message")})
	finally:
		frappe.flags.att_mod_type = None
	if all(r["ok"] for r in results):
		return _ok({"days": results}, "2 days marked Absent")
	return _fail("; ".join("{0}: {1}".format(r["date"], r["message"]) for r in results if not r["ok"]), "validation_error", {"days": results})


@frappe.whitelist()
def get_face_status(employee=None):
	doc = _require_employee(employee) if employee else _get_current_employee()
	face = _active_face(doc.name)
	return {"employee": doc.name, "registered": bool(face), "last_updated_on": face.last_updated_on if face else None, **_face_approval.status_extra(doc.name)}


@frappe.whitelist()
def get_face_engine_status():
	_require_login()
	return face_engine_status()


@frappe.whitelist()
def register_employee_face(employee=None, face_image=None, liveness_challenge=None, liveness_frames=None):
	_require_login()
	if not employee or not frappe.db.exists("Employee", employee):
		return _fail("Employee is required.", "validation_error")
	if _face_approval.is_self_registrant(employee) and not _can_access_admin():
		return _face_approval.submit_self_face(employee, face_image, liveness_challenge, liveness_frames)
	if not _can_manage_employee(employee):
		return _fail("You do not have permission for this employee.", "permission_denied")
	# ACTIVE liveness (sites with jew_hrms_liveness_mode = "active"): the person being enrolled must pass the
	# live scan, and the server picks the frontal frame that becomes the template - so a photo (or a screen)
	# cannot be enrolled as someone's face.
	from jew_hrms_mobile import liveness_active, liveness_service
	if liveness_service.active_enabled():
		live_ok, live_res = liveness_active.verify_active(employee, liveness_challenge, liveness_frames, scope="reg")
		if not live_ok:
			return _fail(live_res.get("message"), live_res.get("code", "liveness_failed"))
		face_image = live_res["frame"]
	if not face_image:
		return _fail("Capture face before saving template.", "no_face_detected")
	face_result = register_face(employee, face_image)
	if not face_result.get("ok"):
		return _fail(face_result.get("message", "Face template could not be created."), face_result.get("code", "face_not_matched"), {"face": face_result})
	# 10 Dec 2026: the same face may not be registered on two employees (ghost / duplicate records, registering for someone else)
	_dup_msg = _duplicate_face_refusal(employee, face_result.get("encoding"), face_image)
	if _dup_msg:
		return _fail(_dup_msg, "duplicate_face")
	for old in frappe.get_list("JEW Employee Face", filters={"employee": employee, "is_active": 1}, pluck="name", ignore_permissions=True):
		frappe.db.set_value("JEW Employee Face", old, "is_active", 0)
	doc = frappe.new_doc("JEW Employee Face")
	doc.employee = employee
	doc.user = frappe.db.get_value("Employee", employee, "user_id")
	doc.face_encoding = serialize_encoding(face_result["encoding"])
	doc.face_template = doc.face_encoding
	doc.is_active = 1
	doc.registered_by = frappe.session.user
	doc.registered_on = now_datetime()
	doc.last_updated_on = now_datetime()
	doc.insert(ignore_permissions=True)
	doc.face_image = _save_face_image(employee, face_image, doc.name)
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return _ok({"face": doc.name, "employee": employee}, "Face registered")


@frappe.whitelist()
def update_employee_face(employee=None, face_image=None, liveness_challenge=None, liveness_frames=None):
	return register_employee_face(employee=employee, face_image=face_image, liveness_challenge=liveness_challenge, liveness_frames=liveness_frames)


@frappe.whitelist()
def get_locations(include_inactive=0):
	_require_login()
	if not (_can_access_admin() or _is_any_dept_head()):
		frappe.throw(_("Permission denied"), frappe.PermissionError)
	# We gate access ourselves above; dept heads hold no role-perm on the custom
	# location doctype, so read it with ignore_permissions (get_all also skips perms).
	# Retired (inactive) locations - e.g. duplicates merged into one - are hidden from the
	# admin screen by default; pass include_inactive=1 to list them too.
	filters = {} if _bool(include_inactive) else {"is_active": 1}
	return _ok({"locations": frappe.get_all("JEW Attendance Location", filters=filters, fields=["name", "location_name", "latitude", "longitude", "default_radius_meter", "is_active"], order_by="modified desc", ignore_permissions=True)})


@frappe.whitelist()
def save_location(name=None, location_name=None, latitude=None, longitude=None, default_radius_meter=100, is_active=1):
	_require_login()
	if not (_can_access_admin() or _is_any_dept_head()):
		frappe.throw(_("Permission denied"), frappe.PermissionError)
	doc = frappe.get_doc("JEW Attendance Location", name) if name else frappe.new_doc("JEW Attendance Location")
	doc.location_name = location_name
	doc.latitude = latitude
	doc.longitude = longitude
	doc.default_radius_meter = int(default_radius_meter or 100)
	doc.is_active = int(is_active or 0)
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return _ok({"location": doc.name}, "Location saved")


@frappe.whitelist()
def delete_location(name=None):
	_require_login()
	if not (_can_access_admin() or _is_any_dept_head()):
		frappe.throw(_("Permission denied"), frappe.PermissionError)
	if not name:
		return _fail("Location is required.", "validation_error")
	frappe.delete_doc("JEW Attendance Location", name, ignore_permissions=True)
	frappe.db.commit()
	return _ok(message="Location deleted")


def _resolve_attendance_location(location):
	if not location:
		return None
	location = str(location).strip()
	if frappe.db.exists("JEW Attendance Location", location):
		return location
	if location.endswith(")") and "(" in location:
		maybe_name = location.rsplit("(", 1)[1].rstrip(")").strip()
		if frappe.db.exists("JEW Attendance Location", maybe_name):
			return maybe_name
	return frappe.db.get_value("JEW Attendance Location", {"location_name": location}, "name")


@frappe.whitelist()
def assign_employee_location(employee=None, location=None, radius_meter=None):
	_require_login()
	if not employee or not frappe.db.exists("Employee", employee):
		return _fail("Employee is required.", "validation_error")
	if not _can_manage_employee(employee):
		return _fail("You do not have permission to assign locations for this employee.", "permission_denied")
	if not location:
		return _fail("Location is required.", "validation_error")
	location_name = _resolve_attendance_location(location)
	if not location_name:
		return _fail("Selected location not found.", "not_found")
	name = frappe.db.get_value("JEW Employee Location Assignment", {"employee": employee, "location": location_name}, "name")
	doc = frappe.get_doc("JEW Employee Location Assignment", name) if name else frappe.new_doc("JEW Employee Location Assignment")
	doc.employee = employee
	doc.location = location_name
	radius = int(radius_meter or frappe.db.get_value("JEW Attendance Location", location_name, "default_radius_meter") or 100)
	cap = _hod_radius_cap(employee)
	doc.radius_meter = min(radius, cap) if cap is not None else radius   # 15 Dec 2026: a Dept Head stays within the Rules Center limit
	doc.is_active = 1
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return _ok({"assignment": doc.name, "employee": employee, "location": location_name}, "Location assigned successfully.")


@frappe.whitelist()
def remove_employee_location(assignment=None, employee=None, location=None):
	_require_login()
	name = assignment or frappe.db.get_value("JEW Employee Location Assignment", {"employee": employee, "location": location}, "name")
	if not name or not frappe.db.exists("JEW Employee Location Assignment", name):
		return _fail("Assignment is required.", "validation_error")
	target_emp = frappe.db.get_value("JEW Employee Location Assignment", name, "employee")   # always the assignment's own employee
	if not _can_manage_employee(target_emp):
		return _fail("You do not have permission for this employee.", "permission_denied")
	frappe.db.set_value("JEW Employee Location Assignment", name, "is_active", 0)
	frappe.db.commit()
	return _ok(message="Location assignment removed")


# 15 Dec 2026: Locations screen - a Department Head (and HR / Admin) can change the geofence radius of a location
# assigned to one of his staff. HR / Admin / MD have no upper limit; a Department Head can set at most the Rules Center
# "mark.hod_max_radius" (default 100 m), so he can tighten a radius but not open it wider than the company limit.
LOC_RADIUS_MIN = 20


def _hod_radius_cap(employee=None):
	"""None = no limit (HR / Admin / MD, i.e. no HOD scope). A Department Head: the Rules Center limit (default 100 m)."""
	if _hod_scope() is None:
		return None
	try:
		return max(LOC_RADIUS_MIN, int(float(_hr_rule("mark.hod_max_radius", 100, employee) or 100)))
	except Exception:
		return 100


@frappe.whitelist()
def set_employee_location_radius(assignment=None, radius_meter=None):
	_require_login()
	if not assignment or not frappe.db.exists("JEW Employee Location Assignment", assignment):
		return _fail("Assignment is required.", "validation_error")
	doc = frappe.get_doc("JEW Employee Location Assignment", assignment)
	if not _can_manage_employee(doc.employee):
		return _fail("You do not have permission for this employee.", "permission_denied")
	if not int(doc.is_active or 0):
		return _fail("This location is no longer assigned.", "validation_error")
	try:
		radius = int(round(float(radius_meter)))
	except (TypeError, ValueError):
		return _fail("Enter the radius in metres.", "validation_error")
	if radius < LOC_RADIUS_MIN:
		return _fail("Radius must be at least 20 m.", "validation_error")
	cap = _hod_radius_cap(doc.employee)
	if cap is not None and radius > cap:
		return _fail("Department Heads can set a radius of at most {0} m. Ask HR for a bigger radius.".format(cap), "validation_error")
	old = doc.radius_meter
	doc.radius_meter = radius
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return _ok({"assignment": doc.name, "employee": doc.employee, "location": doc.location, "radius_meter": radius, "old_radius_meter": old}, "Radius changed")


@frappe.whitelist()
def get_employee_locations(employee=None):
	if employee and frappe.db.exists("Employee", employee) and _can_manage_employee(employee):
		return _ok({"employee": employee, "locations": _assigned_locations(employee)})   # admin / HOD for his own staff
	doc = _require_employee(employee) if employee else _get_current_employee()
	return _ok({"employee": doc.name, "locations": _assigned_locations(doc.name)})


@frappe.whitelist()
def get_staff_locations():
	"""Locations screen list: every active employee this user may manage (HOD: only his own staff) with the names of
	the locations assigned to him - so a location can be seen and removed without opening each employee one by one."""
	_require_login()
	if not (_can_access_admin() or _is_any_dept_head()):
		return _fail("You do not have permission.", "permission_denied")
	scope = _hod_scope()
	if _can_access_admin() and scope is None:
		names = None
	elif scope is not None:
		names = sorted(scope)
	else:
		names = sorted(set(_dept_head_team()) | {e.name for e in [_get_employee_for_user()] if e})
	filters = {"status": "Active"}
	if names is not None:
		filters["name"] = ["in", names or ["__none__"]]
	emps = frappe.get_all("Employee", filters=filters, fields=["name", "employee_name", "designation", "department", "custom_project"], order_by="employee_name asc", limit_page_length=0)
	ids = [e.name for e in emps]
	projects = {p.name: p.project_name for p in frappe.get_all("Project", fields=["name", "project_name"])}
	locs = {l.name: l for l in frappe.get_all("JEW Attendance Location", filters={"is_active": 1}, fields=["name", "location_name", "default_radius_meter"], limit_page_length=0)}
	by_emp = {}
	for a in frappe.get_all("JEW Employee Location Assignment", filters={"is_active": 1, "employee": ["in", ids or ["__none__"]]}, fields=["name", "employee", "location", "radius_meter"], limit_page_length=0):
		l = locs.get(a.location)
		if l:
			by_emp.setdefault(a.employee, []).append({"assignment": a.name, "name": l.name, "location_name": l.location_name or l.name, "radius_meter": a.radius_meter or l.default_radius_meter or 100})
	rows = [{"employee": e.name, "employee_name": e.employee_name or e.name, "designation": e.designation or "", "department": e.department or "",
		"project": projects.get(e.custom_project, e.custom_project or ""), "locations": sorted(by_emp.get(e.name, []), key=lambda x: x["location_name"])} for e in emps]
	return _ok({"staff": rows, "count": len(rows), "with_location": sum(1 for r in rows if r["locations"])})


def _desk_allowed_leave_types():
	"""Leave Type names allowed by the Desk Leave Application's `leave_type`
	link_filters Property Setter, so the mobile picker mirrors the Desk EXACTLY
	(currently Casual Leave / Privilege Leave / Leave Without Pay). Returns a set
	of names, or None if no such filter is configured (then all types show)."""
	try:
		val = frappe.db.get_value(
			"Property Setter",
			{"doc_type": "Leave Application", "field_name": "leave_type", "property": "link_filters"},
			"value",
		)
		if not val:
			return None
		allowed = set()
		for f in json.loads(val):
			# f like ["Leave Type", "name", "in", ["Casual Leave", ...]]
			if len(f) >= 4 and str(f[1]) == "name" and str(f[2]).lower() == "in" and isinstance(f[3], (list, tuple)):
				allowed.update(f[3])
		return allowed or None
	except Exception:
		return None


# ---- Pending leave counts against the balance at once (OFF unless site_config has "jew_pending_leave_counts": 1).
# A leave that has been applied for but is still waiting for approval (Dept Head / MD / HR) already reduces the shown CL / PL balance and
# blocks further applications beyond it. Cancel / reject -> it is no longer pending -> the same days come back. Approved leave is deducted by
# HRMS itself (leave ledger), so nothing is ever deducted twice.
def _pending_leave_counts_on():
	return bool(cint(_hr_rule("leave.pending", frappe.conf.get("jew_pending_leave_counts"))))


def _pending_leave_days(employee, leave_type, period_from, period_to, exclude_name=None):
	filters = {"employee": employee, "leave_type": leave_type, "docstatus": 0, "from_date": ["between", [period_from, period_to]],
	           "jew_hrms_approval_status": ["in", [APPROVAL_STATUSES["pending_dept_head"], APPROVAL_STATUSES["pending_md"], APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]]]}
	if exclude_name:
		filters["name"] = ["!=", exclude_name]
	return sum(flt(r.total_leave_days) for r in frappe.get_all("Leave Application", filters=filters, fields=["total_leave_days"]))


def validate_leave_application_pending_balance(doc, method=None):
	"""Leave Application validate hook: a NEW (or re-dated) request may not exceed the balance left after the employee's other still-pending
	requests of the same leave type are counted."""
	if not _pending_leave_counts_on() or doc.docstatus != 0 or not (doc.get("employee") and doc.get("leave_type") and doc.get("from_date") and doc.get("to_date")):
		return
	if not doc.is_new() and not any(doc.has_value_changed(f) for f in ("leave_type", "from_date", "to_date", "half_day")):
		return
	lt = frappe.db.get_value("Leave Type", doc.leave_type, ["is_lwp", "allow_negative"], as_dict=True) or frappe._dict()
	if lt.get("is_lwp") or lt.get("allow_negative"):
		return
	from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on
	bal = get_leave_balance_on(doc.employee, doc.leave_type, doc.from_date, doc.to_date, consider_all_leaves_in_the_allocation_period=True, for_consumption=True)
	left = flt((bal or {}).get("leave_balance_for_consumption"))
	alloc = frappe.get_all("Leave Allocation", filters={"employee": doc.employee, "leave_type": doc.leave_type, "docstatus": 1, "from_date": ["<=", doc.from_date], "to_date": [">=", doc.from_date]}, fields=["from_date", "to_date"], limit=1)
	if not alloc:
		return
	pending = _pending_leave_days(doc.employee, doc.leave_type, alloc[0].from_date, alloc[0].to_date, exclude_name=None if doc.is_new() else doc.name)
	if pending and left - pending < flt(doc.total_leave_days):
		frappe.throw(_("Insufficient leave balance for {0}: {1} day(s) left after counting {2} day(s) you have already applied for and are waiting for approval.").format(doc.leave_type, max(left - pending, 0), pending))


def _employee_selectable_leave_types(employee):
	"""Leave Types an employee can pick, mirroring the Desk Leave Application's
	leave_type link field (restricted to the Desk's link_filters when configured).
	Each row is annotated for the mobile picker:
	  * allocated types carry the live remaining balance (get_leave_balance_on),
	  * unlimited (is_lwp) types are flagged (no allocation needed), and
	  * the rest are flagged has_allocation=False (selectable, but the backend will
	    reject on submit with a clear "allocation not found" message).
	Ordered allocated-first, then unlimited, then the rest. `balances` (used for the
	summary cards) holds only the allocated types. Returns (balances, selectable)."""
	day = getdate(today())
	allowed = _desk_allowed_leave_types()
	try:
		from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on
	except Exception:
		get_leave_balance_on = None
	allocations = frappe.get_list(
		"Leave Allocation",
		filters={"employee": employee, "docstatus": 1, "from_date": ["<=", day], "to_date": [">=", day]},
		fields=["leave_type", "total_leaves_allocated", "from_date", "to_date"],
		ignore_permissions=True,
	)
	alloc_totals, alloc_period = {}, {}
	for a in allocations:
		alloc_totals[a.leave_type] = flt(alloc_totals.get(a.leave_type, 0)) + flt(a.total_leaves_allocated)
		alloc_period[a.leave_type] = (a.from_date, a.to_date)
	balances = []
	selectable = []
	for t in frappe.get_all("Leave Type", fields=["name", "leave_type_name", "is_lwp"], order_by="name asc"):
		if allowed is not None and t.name not in allowed:
			continue
		lt = t.name
		is_lwp = int(t.is_lwp or 0)
		has_alloc = lt in alloc_totals
		# Use each type's own name (NOT the REQUIRED_LEAVE_TYPES display remap) so
		# the duplicate short-code records (CL / PL) stay visually distinct from the
		# full-name types instead of masquerading as them with the same label.
		lt_name = t.leave_type_name or lt
		allocated = flt(alloc_totals[lt]) if has_alloc else None
		balance = None
		if has_alloc:
			balance = allocated
			if get_leave_balance_on:
				try:
					if _pending_leave_counts_on():   # count approved leaves dated later in the year too, so a leave reduces the balance as soon as it is booked
						balance = flt(get_leave_balance_on(employee, lt, day, consider_all_leaves_in_the_allocation_period=True))
					else:
						balance = flt(get_leave_balance_on(employee, lt, day))
				except Exception:
					balance = allocated
			pending_days = 0.0
			if _pending_leave_counts_on() and not is_lwp:
				pending_days = _pending_leave_days(employee, lt, alloc_period[lt][0], alloc_period[lt][1])
				balance = flt(balance) - pending_days
			balances.append({"leave_type": lt, "leave_type_name": lt_name, "total_leaves_allocated": allocated, "unused_leaves": balance, "balance": balance, "pending": pending_days})
		selectable.append({
			"leave_type": lt, "leave_type_name": lt_name, "is_lwp": is_lwp,
			"allocated": allocated, "balance": balance,
			"unlimited": bool(is_lwp), "has_allocation": has_alloc,
			# Allocated type with 0 (or negative) balance left -> not selectable in the app.
			"disabled": bool(has_alloc and not is_lwp and (balance is None or balance <= 0)),
		})
	rank = lambda r: (0 if r["has_allocation"] else 1 if r["unlimited"] else 2, r["leave_type_name"])
	selectable.sort(key=rank)
	return balances, selectable


@frappe.whitelist()
def get_leave_dashboard():
	employee = _get_current_employee()
	balances, selectable = _employee_selectable_leave_types(employee.name)
	hide_bal = _np26_is_site_employee(employee.name)
	if hide_bal:
		balances = []
		for s in selectable:
			s["balance"] = None
			s["allocated"] = None
			s["hide_balance"] = True
	recent = get_my_leaves(limit=5).get("leaves", [])
	return _ok({"balances": balances, "selectable_types": selectable, "recent": recent, "hide_balance": hide_bal})


@frappe.whitelist()
def get_leave_types():
	# The Leave Type list is non-sensitive and every logged-in employee needs it to apply.
	# Read it with ignore_permissions: users created without the Employee role (Website User,
	# roles: All/Guest) otherwise get "Insufficient Permission for Leave Type" and the app
	# showed an empty leave picker.
	_require_login()
	leave_types = frappe.get_list("Leave Type", fields=["name", "leave_type_name", "is_lwp"], order_by="name asc", ignore_permissions=True)
	if not leave_types:
		return _fail("Leave type is not configured. Please contact HR/Admin.", "leave_type_not_configured")
	for row in leave_types:
		if row.name in REQUIRED_LEAVE_TYPES:
			row.leave_type_name = REQUIRED_LEAVE_TYPES[row.name]
	return _ok({"leave_types": leave_types})


@frappe.whitelist()
def get_leave_policy():
	_require_admin()
	return get_leave_types()


@frappe.whitelist()
def save_leave_type(name=None, leave_type_name=None, is_lwp=0):
	_require_admin()
	if not name and not leave_type_name:
		return _fail("Leave type is required.", "validation_error")
	name = (name or leave_type_name or "").strip()
	doc = frappe.get_doc("Leave Type", name) if frappe.db.exists("Leave Type", name) else frappe.new_doc("Leave Type")
	if doc.is_new():
		doc.leave_type_name = name
	else:
		doc.leave_type_name = leave_type_name or doc.leave_type_name or name
	if doc.meta.has_field("is_lwp"):
		doc.is_lwp = int(_bool(is_lwp) or name.upper() == "LWP")
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return _ok({"leave_type": doc.name}, "Leave type saved")


def _leave_overlap_exists(employee, from_dt, to_dt, exclude=None):
	"""True if an active (non-Rejected/Cancelled) Leave Application already covers
	any day in [from_dt, to_dt] for this employee. Checks BOTH the standard
	`status` field and the custom `jew_hrms_approval_status` field as terminal-
	state defense in depth: a record can end up with status still "Open" while
	jew_hrms_approval_status already says Cancelled/Rejected-by-X (e.g. from a
	direct Desk edit that only touched one field) - sync_leave_terminal_status()
	now prevents new desyncs going forward, but this guard also makes the
	overlap check itself robust against any that already exist or slip through."""
	terminal_approval_statuses = [
		APPROVAL_STATUSES["cancelled"],
		APPROVAL_STATUSES["rejected"],
		APPROVAL_STATUSES["rejected_dept_head"],
		APPROVAL_STATUSES["rejected_md"],
		APPROVAL_STATUSES["rejected_hr"],
	]
	filters = {
		"employee": employee,
		"from_date": ["<=", to_dt],
		"to_date": [">=", from_dt],
		"status": ["not in", ["Rejected", "Cancelled"]],
	}
	if exclude:
		filters["name"] = ["!=", exclude]
	for row in frappe.get_all("Leave Application", filters=filters, fields=["name", "jew_hrms_approval_status"]):
		if row.get("jew_hrms_approval_status") not in terminal_approval_statuses:
			return True
	return False


def _has_leave_allocation(employee, leave_type, from_dt, to_dt):
	if str(leave_type).upper() == "LWP":
		return True
	leave_type_doc = frappe.get_doc("Leave Type", leave_type)
	if leave_type_doc.get("is_lwp"):
		return True
	return bool(frappe.db.exists("Leave Allocation", {"employee": employee, "leave_type": leave_type, "docstatus": 1, "from_date": ["<=", from_dt], "to_date": [">=", to_dt]}))


def _check_casual_monthly_cap(employee, leave_type, from_dt, to_dt, is_half_day, exclude=None):
	"""Casual Leave is limited to CASUAL_LEAVE_MONTHLY_CAP days per calendar month
	(of from_dt). Counts existing non-rejected/cancelled CL in that month. Returns a
	_fail(...) dict if the cap would be exceeded, else None."""
	if str(leave_type) not in CASUAL_LEAVE_TYPES:
		return None
	cap = flt(_hr_rule("leave.cl_cap", CASUAL_LEAVE_MONTHLY_CAP, employee))
	this_days = 0.5 if is_half_day else (date_diff(to_dt, from_dt) + 1)
	mstart = frappe.utils.get_first_day(from_dt)
	mend = frappe.utils.get_last_day(from_dt)
	filters = {
		"employee": employee,
		"leave_type": ["in", list(CASUAL_LEAVE_TYPES)],
		"from_date": ["between", [mstart, mend]],
		"status": ["not in", ["Rejected", "Cancelled"]],
		"docstatus": ["<", 2],
	}
	if exclude:
		filters["name"] = ["!=", exclude]
	used = 0.0
	for r in frappe.get_all("Leave Application", filters=filters, fields=["total_leave_days", "half_day", "from_date", "to_date"], ignore_permissions=True):
		if r.get("total_leave_days"):
			used += flt(r.total_leave_days)
		elif r.get("half_day"):
			used += 0.5
		else:
			used += (date_diff(r.to_date, r.from_date) + 1)
	if used + this_days > cap:
		return _fail(
			"Casual Leave is limited to {0} days per month. You already have {1} day(s) of Casual Leave this month; this {2}-day request would exceed that.".format(
				_num_text(cap), (int(used) if used == int(used) else used), (int(this_days) if this_days == int(this_days) else this_days)),
			"casual_monthly_cap_exceeded")
	return None


def sync_leave_terminal_status(doc, method=None):
	"""validate hook backstop: keep the standard `status` field in sync with the
	custom jew_hrms_approval_status whenever the latter has already reached a
	terminal Cancelled/Rejected variant. This has to be unbypassable because Desk
	lets HR edit either field directly on the form (not only via cancel_leave()/
	reject_leave()), and _leave_overlap_exists()/_check_casual_monthly_cap() key
	off the standard `status` field only - a desync there (approval_status says
	Cancelled/Rejected but status still says Open) silently makes a resolved
	leave keep blocking new applications for the same dates forever."""
	if not doc.meta.has_field("jew_hrms_approval_status"):
		return
	appr = doc.get("jew_hrms_approval_status")
	if not appr:
		return
	if appr == APPROVAL_STATUSES["cancelled"] and doc.status != "Cancelled":
		doc.status = "Cancelled"
	elif appr in (
		APPROVAL_STATUSES["rejected"],
		APPROVAL_STATUSES["rejected_dept_head"],
		APPROVAL_STATUSES["rejected_md"],
		APPROVAL_STATUSES["rejected_hr"],
	) and doc.status != "Rejected":
		doc.status = "Rejected"


def validate_leave_application_cl_cap(doc, method=None):
	"""Enforce the Casual Leave monthly cap on EVERY Leave Application save —
	whether created via Desk directly or via the mobile app's apply_leave() API.
	apply_leave() already checks this before insert for a clean API error; this
	hook is the universal, unbypassable backstop (registered as `validate` in
	hooks.py, so it also re-runs on submit and on any later edit)."""
	if str(doc.get("leave_type")) not in CASUAL_LEAVE_TYPES:
		return
	error = _check_casual_monthly_cap(
		doc.employee, doc.leave_type, doc.from_date, doc.to_date, bool(doc.get("half_day")), exclude=doc.name
	)
	if error:
		frappe.throw(error.get("message") or "Casual Leave monthly cap exceeded.")


def _system_manager_emails():
	"""Enabled emails of everyone holding the System Manager role - the people who
	should hear about infrastructure-level problems (like an SMTP daily-limit
	error), as opposed to _leave_approver_emails() which is scoped to the HRMS
	approval roles only."""
	users = frappe.get_all("Has Role", filters={"role": "System Manager", "parenttype": "User"}, pluck="parent")
	emails = []
	for u in set(users):
		if u in ("Administrator", "Guest"):
			continue
		info = frappe.db.get_value("User", u, ["email", "enabled"], as_dict=True)
		if info and info.enabled and info.email and "@" in info.email:
			emails.append(info.email)
	return sorted(set(emails))


def notify_admins_of_failed_emails():
	"""Scheduled every 15 minutes: alert System Managers the moment any outgoing
	email finally fails for good (retry limit exhausted - e.g. Gmail's daily
	sending-limit error). By default Frappe's own EmailQueue.notify_failed_email()
	only notifies whoever originally triggered that one email (its `owner`), so
	unless that happens to be a System Manager the failure can sit unnoticed for
	hours (as happened with the 366-email Gmail-quota backlog found this
	session). Email Queue status updates go through frappe.db.set_value directly
	(bypassing doc events), so a doc_event hook can't catch this - polling the
	jew_hrms_admin_notified marker is the reliable way. One digest notification
	per run (not one per failed email) so a burst of failures doesn't spam."""
	if not frappe.get_meta("Email Queue").has_field("jew_hrms_admin_notified"):
		return
	failed = frappe.get_all(
		"Email Queue",
		filters={"status": "Error", "jew_hrms_admin_notified": 0},
		fields=["name", "reference_doctype", "reference_name"],
		limit_page_length=0,
	)
	if not failed:
		return
	recipients = _system_manager_emails()
	if recipients:
		sample = failed[0]
		ref = "{0} {1}".format(sample.reference_doctype, sample.reference_name) if sample.reference_doctype else "no linked document"
		subject = "{0} email(s) failed to send (e.g. {1}) - check Email Queue for details.".format(len(failed), ref)
		try:
			from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification
			enqueue_create_notification(recipients, {
				"type": "Alert",
				"document_type": "Email Queue",
				"document_name": sample.name,
				"subject": subject,
			})
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS admin email-failure notification failed")
	for row in failed:
		frappe.db.set_value("Email Queue", row.name, "jew_hrms_admin_notified", 1)
	frappe.db.commit()


def _leave_approver_emails():
	"""Enabled emails of the leave approvers (JEW HRMS HR / Admin / Owner)."""
	users = set()
	for role in ("JEW HRMS HR", "JEW HRMS Admin", "JEW HRMS Owner"):
		for u in frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent"):
			users.add(u)
	emails = []
	for u in users:
		if u in ("Administrator", "Guest"):
			continue
		info = frappe.db.get_value("User", u, ["email", "enabled"], as_dict=True)
		if info and info.enabled and info.email and "@" in info.email:
			emails.append(info.email)
	return sorted(set(emails))


def _send_leave_apply_mail(doc, employee_doc):
	"""Email the approvers when a leave is applied. Best-effort — never breaks apply."""
	try:
		recipients = _leave_approver_emails()
		if not recipients:
			return
		link = frappe.utils.get_url() + "/jew-hrms/m"
		days = "0.5 (Half Day)" if int(doc.get("half_day") or 0) else str(frappe.utils.date_diff(doc.to_date, doc.from_date) + 1)
		subject = "Leave request: {0} ({1})".format(employee_doc.employee_name, doc.leave_type)
		message = (
			"<p>A new leave request needs your approval.</p>"
			"<table cellpadding='6' style='border-collapse:collapse'>"
			"<tr><td><b>Employee</b></td><td>{emp}</td></tr>"
			"<tr><td><b>Leave type</b></td><td>{lt}</td></tr>"
			"<tr><td><b>From</b></td><td>{fr}</td></tr>"
			"<tr><td><b>To</b></td><td>{to}</td></tr>"
			"<tr><td><b>Days</b></td><td>{days}</td></tr>"
			"<tr><td><b>Reason</b></td><td>{reason}</td></tr>"
			"</table>"
			"<p><a href='{link}'>Open the JEW HRMS app to approve / reject</a></p>"
		).format(
			emp=frappe.utils.escape_html(employee_doc.employee_name or ""), lt=frappe.utils.escape_html(doc.leave_type or ""),
			fr=_fmt_dmy(doc.from_date), to=_fmt_dmy(doc.to_date),
			days=days, reason=frappe.utils.escape_html(doc.get("description") or "-"), link=link,
		)
		frappe.sendmail(recipients=recipients, subject=subject, message=message, sender=_hrms_sender_email(),
		                reference_doctype="Leave Application", reference_name=doc.name)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS leave apply mail failed")


# ── Multi-stage leave approval workflow ─────────────────────────────────────
# Flow: apply → Department Head → MD → HR (final) → Approved. The Department Head
# stage is skipped when the employee's `custom_reports_direct_to_owner` is set or
# no `custom_dept_head_email` is configured. MD stage waits for the MD (reminder mail every 3 days, no auto-advance). Emails are TARGETED (applicant + the one next approver),
# never blasted to every approver-role holder.

def _employee_dept_head_email(employee_doc):
	email = (employee_doc.get("custom_dept_head_email") or "").strip()
	return email if email and "@" in email else None


def _leave_skips_md(doc):
	"""Same-day / backdated leaves bypass the MD stage (Dept Head -> HR). Detected by
	the application being made on or after the leave's own start date
	(from_date <= creation). A future-dated leave (applied in advance) still follows
	the full Dept Head -> MD -> HR chain."""
	try:
		created = getdate(doc.get("creation")) if doc.get("creation") else getdate(today())
		fd = doc.get("from_date")
		return bool(fd and getdate(fd) <= created)
	except Exception:
		return False


LEAVE_DH_MD_ROLE = "JEW HRMS Dept Head MD"


def _approver_is_md_like(user):
	"""True when this approver is ALSO an MD: either a JEW HRMS Owner (the global MDs), or a holder of the
	"JEW HRMS Dept Head MD" role - people who are the MD of their own team but are NOT the MD of everyone
	(so they must not receive / approve every other employee's MD stage). A Department Head who is MD
	approves ONCE: their Dept Head approval sends the leave straight to HR, the MD stage is bypassed."""
	if not user:
		return False
	emails = {e.lower() for e in set(_md_emails()) | set(_role_emails(LEAVE_DH_MD_ROLE))}
	if str(user).lower() in emails:
		return True
	uemail = (frappe.db.get_value("User", user, "email") or "").lower()
	return bool(uemail) and uemail in emails


# SOLE APPROVER: site_config "jew_sole_approver" = {"HR-EMP-xxxxx": "approver@email"}. Every request of such an employee (leave, late/early,
# on duty, regularization) is decided by that ONE person and his decision is final - no MD / HR stage. Empty config = no effect.
def _sole_approver(employee, name=None):
	if name and str(name) in [str(x) for x in (frappe.conf.get("jew_sole_approver_legacy") or [])]:
		return None   # request already pending before the rule started: stays on its old route
	m = _hr_rule("appr.sole", frappe.conf.get("jew_sole_approver")) or {}
	v = m.get(employee) if isinstance(m, dict) and employee else None
	return str(v).strip().lower() if v else None


def _is_sole_approver_user(employee, user=None, name=None):
	sole = _sole_approver(employee, name)
	if not sole:
		return False
	u = str(user or frappe.session.user).lower()
	return u == sole or str(frappe.db.get_value("User", user or frappe.session.user, "email") or "").lower() == sole


def _sole_visible(employee, user=None, name=None):
	"""True unless the employee has a sole approver and `user` is not that person."""
	return (not _sole_approver(employee, name)) or _is_sole_approver_user(employee, user, name)


def _initial_leave_stage(employee_doc, from_date=None):
	"""(status, level) for a brand-new leave: Department Head unless the employee
	reports direct to owner or has no dept head configured (then straight to MD).
	EXCEPTION: a same-day or backdated application (from_date <= today, e.g. applied
	the same morning, or a day late because the employee forgot) skips Dept
	Head/MD entirely and goes straight to HR - by the time the leave day has
	already started or passed, routing it through the normal multi-stage chain
	first doesn't reflect reality; HR handles these directly.
	ALSO skipped when the employee's configured Department Head IS the MD
	(custom_dept_head_email matches an MD/JEW HRMS Owner user's email) - without
	this, the MD got two separate emails and had to click Approve twice (once as
	'Department Head', once as 'MD') for the exact same leave before it reached
	HR. Treated exactly like custom_reports_direct_to_owner: straight to a single
	MD stage, which already auto-advances straight to HR once approved."""
	if _sole_approver(employee_doc.name):
		return APPROVAL_STATUSES["pending_dept_head"], LEAVE_LEVELS["dept_head"]
	dept_head_email = _employee_dept_head_email(employee_doc)
	if from_date and getdate(from_date) <= getdate(today()):
		# Same-day / backdated: Department Head approves first, then straight to HR
		# (MD stage skipped - see _leave_skips_md). No Dept Head, or a Dept Head who is
		# already an HR approver, goes straight to HR so nobody approves the same leave twice.
		if dept_head_email and dept_head_email.strip().lower() not in {e.lower() for e in _hr_emails()}:
			return APPROVAL_STATUSES["pending_dept_head"], LEAVE_LEVELS["dept_head"]
		return APPROVAL_STATUSES["pending_hr"], LEAVE_LEVELS["hr"]
	skip = _bool(employee_doc.get("custom_reports_direct_to_owner"))
	if dept_head_email and dept_head_email.strip().lower() in {e.lower() for e in _md_emails()}:
		skip = True
	if not skip and dept_head_email:
		return APPROVAL_STATUSES["pending_dept_head"], LEAVE_LEVELS["dept_head"]
	return APPROVAL_STATUSES["pending_md"], LEAVE_LEVELS["md"]


def _role_emails(*role_names):
	users = set()
	for role in role_names:
		for u in frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent"):
			users.add(u)
	emails = []
	for u in users:
		if u in ("Administrator", "Guest"):
			continue
		info = frappe.db.get_value("User", u, ["email", "enabled"], as_dict=True)
		if info and info.enabled and info.email and "@" in info.email:
			emails.append(info.email)
	return sorted(set(emails))


def _md_emails():
	return _role_emails("JEW HRMS Owner")


def _hr_emails():
	return _role_emails("JEW HRMS HR")


def _applicant_email(employee_doc):
	for f in ("user_id", "personal_email", "company_email", "prefered_email"):
		v = employee_doc.get(f)
		if v and "@" in v:
			return v
	return None


def _stage_approver_emails(status, employee_doc, name=None):
	"""The single next-approver recipient list for a pending status."""
	if employee_doc and _sole_approver(employee_doc.name, name) and status in (APPROVAL_STATUSES["pending_dept_head"], APPROVAL_STATUSES["pending_md"], APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]):
		return [_sole_approver(employee_doc.name, name)]
	if status == APPROVAL_STATUSES["pending_dept_head"]:
		e = _employee_dept_head_email(employee_doc)
		return [e] if e else _md_emails()
	if status == APPROVAL_STATUSES["pending_md"]:
		return _md_emails()
	if status in (APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]):
		return _hr_emails()
	return []


def _is_dept_head_of(user, employee_doc):
	dh = _employee_dept_head_email(employee_doc)
	if not dh:
		return False
	if (user or "").lower() == dh.lower():
		return True
	uemail = frappe.db.get_value("User", user, "email")
	return bool(uemail and uemail.lower() == dh.lower())


def _can_manage_employee(employee, user=None):
	"""True if the current user may manage this employee (face / location / etc):
	a full JEW HRMS admin/HR/MD (any employee), or a department head — for their own
	team AND for their own employee record (self face-register / self location assign).
	A plain employee (not a dept head / admin) can NOT self-register — face templates
	stay admin/dept-head controlled."""
	u = user or frappe.session.user
	if _can_access_admin(u):
		return (not employee) or _in_hod_scope(employee, u)   # an HOD with the Admin role: only his own staff
	if not employee:
		return False
	if _is_any_dept_head(u):
		own = _get_employee_for_user(u)
		if own and own.name == employee:
			return True
		try:
			emp_doc = frappe.get_doc("Employee", employee)
		except Exception:
			return False
		return _is_dept_head_of(u, emp_doc)
	return False


def _user_display_name(user):
	"""Also imported by www/leave_email_action.py."""
	if not user:
		return "-"
	return frappe.db.get_value("User", user, "full_name") or user


def _fmt_dmy(date_value):
	"""DD/MM/YYYY, everywhere (emails, notification text, email-action pages) -
	frappe.utils.formatdate() renders using the site's configured date format,
	which on this bench is dd-mm-yyyy (dashes) - not the DD/MM/YYYY (slashes) used
	throughout the mobile app's own UI. Also imported by
	www/late_early_email_action.py and www/leave_email_action.py."""
	if not date_value:
		return "-"
	return frappe.utils.getdate(date_value).strftime("%d/%m/%Y")


def _stage_user_for_role(role):
	for u in frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent"):
		if u not in ("Administrator", "Guest"):
			return u
	return None


def _stage_approver_user(status, employee_doc, name=None):
	"""The single approver USER for a pending stage (dept head = configured email;
	MD = JEW HRMS Owner holder; HR = JEW HRMS HR holder)."""
	if employee_doc and _sole_approver(employee_doc.name, name) and status in (APPROVAL_STATUSES["pending_dept_head"], APPROVAL_STATUSES["pending_md"], APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]):
		return _sole_approver(employee_doc.name, name)
	if status == APPROVAL_STATUSES["pending_dept_head"]:
		return _employee_dept_head_email(employee_doc)
	if status == APPROVAL_STATUSES["pending_md"]:
		return _stage_user_for_role("JEW HRMS Owner")
	if status in (APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]):
		return _stage_user_for_role("JEW HRMS HR")
	return None


def _generate_email_action_token(doc, user):
	"""Issue a single-use, expiring, stage-locked email-action token bound to the
	doc's CURRENT stage + the intended approver. Overwrites any previous token (so an
	old-stage link can no longer be used). Persisted without firing hooks."""
	token = frappe.generate_hash(length=48)
	frappe.db.set_value("Leave Application", doc.name, {
		"email_action_token": token,
		"email_action_token_user": user or "",
		"email_action_token_stage": doc.get("jew_hrms_approval_status"),
		"email_action_token_expiry": add_to_date(now_datetime(), days=cint(_hr_rule("appr.link", EMAIL_ACTION_TOKEN_VALIDITY_DAYS))),
	}, update_modified=False)
	return token


def _validate_email_action_token(token, action):
	"""Validate an email-action token. Returns (doc, None) or (None, error_message).
	For approve/reject the token must still match the doc's CURRENT stage and the doc
	must not be finalised; view is lenient. Imported by www/leave_email_action.py."""
	if not token:
		return None, "Invalid or missing action link."
	name = frappe.db.get_value("Leave Application", {"email_action_token": token}, "name")
	if not name:
		return None, "This link is no longer valid — it may have already been used or superseded."
	doc = frappe.get_doc("Leave Application", name)
	expiry = doc.get("email_action_token_expiry")
	if expiry and get_datetime(expiry) < now_datetime():
		return None, "This action link has expired."
	if action in ("approve", "reject"):
		if doc.docstatus != 0 or str(doc.status) in ("Approved", "Rejected", "Cancelled"):
			return None, "This leave application has already been finalised."
		stage = doc.get("email_action_token_stage")
		if stage and stage != doc.get("jew_hrms_approval_status"):
			return None, "This leave application has already moved to the next stage."
	return doc, None


def _recent_leave_days_count(employee, before_date, window_days=15, exclude_name=None, after=False):
	"""Total APPROVED leave days this employee took in the `window_days` days
	immediately before `before_date` (the 15 days strictly before the new
	application's start date - `before_date` itself is not counted). Shown to
	approvers (Dept Head/MD/HR) alongside a new request so they can see at a
	glance whether this employee has been on leave a lot very recently.
	Overlap with the window is computed per-day, not just "any overlap counts",
	so a leave that only partly falls inside the window is counted correctly."""
	before_date = getdate(before_date)
	if after:   # same figure for the `window_days` days AFTER the reference date (approved leaves already booked ahead)
		window_start = before_date + timedelta(days=1)
		window_end = before_date + timedelta(days=window_days)
	else:
		window_start = before_date - timedelta(days=window_days)
		window_end = before_date - timedelta(days=1)
	if window_end < window_start:
		return 0
	span = {"from_date": ["<=", window_end], "to_date": [">=", window_start]}
	fields = ["name", "from_date", "to_date", "half_day", "half_day_date"]
	rows = frappe.get_all("Leave Application", filters=dict(span, employee=employee, docstatus=1, status="Approved"), fields=fields)
	# leaves still waiting for approval at any stage (Dept Head / MD / HR) count too - they are leave the employee has already asked for
	rows += frappe.get_all("Leave Application", filters=dict(span, employee=employee, docstatus=0, jew_hrms_approval_status=["in", [
		APPROVAL_STATUSES["pending_dept_head"], APPROVAL_STATUSES["pending_md"], APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]]]), fields=fields)
	total = 0.0
	for r in rows:
		if exclude_name and r.name == exclude_name:
			continue
		if r.half_day:
			hd_date = getdate(r.half_day_date or r.from_date)
			if window_start <= hd_date <= window_end:
				total += 0.5
			continue
		overlap_start = max(getdate(r.from_date), window_start)
		overlap_end = min(getdate(r.to_date), window_end)
		if overlap_end >= overlap_start:
			total += (overlap_end - overlap_start).days + 1
	return total


def _leave_email_context(doc, employee_doc):
	"""Common Jinja context for the Leave Email Templates (patches/jew_hrms_leave_md_workflow.py)."""
	if int(doc.get("half_day") or 0):
		total_days = "0.5"
	else:
		total_days = doc.get("total_leave_days") or (frappe.utils.date_diff(doc.to_date, doc.from_date) + 1)
	dh_email = _employee_dept_head_email(employee_doc)
	# Name of whoever ACTUALLY approved a stage (not just the configured Department Head), so the next
	# approver's mail says exactly who has already approved it.
	dh_by_name = _user_display_name(doc.get("dept_head_approved_by")) if doc.get("dept_head_approved_by") else (_user_display_name(dh_email) if dh_email else "-")
	md_by_name = _user_display_name(doc.get("owner_approved_by")) if doc.get("owner_approved_by") else _user_display_name(_stage_user_for_role("JEW HRMS Owner"))
	return {
		"dept_head_approved_by_name": dh_by_name,
		"md_approved_by_name": md_by_name,
		"dept_head_remarks": doc.get("dept_head_approval_remarks") or "",
		"employee_name": employee_doc.employee_name or employee_doc.name,
		"employee_id": employee_doc.name,
		"department": employee_doc.get("department") or "-",
		"leave_type": doc.leave_type,
		"from_date": _fmt_dmy(doc.from_date),
		"to_date": _fmt_dmy(doc.to_date),
		"total_leave_days": total_days,
		"leave_reason": doc.get("description") or "-",
		"leave_application_id": doc.name,
		"company_name": doc.get("company") or employee_doc.get("company") or "Jain Engineering Works (India) Private Limited",
		"department_head_name": _user_display_name(dh_email) if dh_email else "-",
		"md_name": _user_display_name(_stage_user_for_role("JEW HRMS Owner")),
		"hr_approver_name": _user_display_name(_stage_user_for_role("JEW HRMS HR")),
		"department_head_approval_date": frappe.utils.format_datetime(doc.get("dept_head_approved_on")) if doc.get("dept_head_approved_on") else "-",
		"leave_application_link": frappe.utils.get_url() + "/jew-hrms/m",
		"approve_link": "", "reject_link": "", "attachment_view_link": "",
		"has_attachment": bool(doc.get("attachment")),
		# Stage-aware wording for the leave e-mail templates (the old templates always claimed "forwarded to the MD /
		# Pending MD Approval" even when the leave really went straight to HR, or when the Department Head IS the MD).
		"current_status": doc.get("jew_hrms_approval_status") or "",
		"forwarded_clause": (
			" and forwarded to the Managing Director for the second level of approval"
			if doc.get("jew_hrms_approval_status") == APPROVAL_STATUSES["pending_md"]
			else " and forwarded to HR for final approval"
			if doc.get("jew_hrms_approval_status") in (APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"])
			else ""
		),
		"hr_approved_text": (
			"approved by the Department Head ({0}) and the Managing Director ({1})".format(dh_by_name, md_by_name)
			if doc.get("dept_head_approved_by") and doc.get("owner_approved_by")
			else "approved by the Managing Director (the employee's Department Head is also the MD, so a single approval was enough)"
			if doc.get("owner_approved_by")
			else "approved by the Department Head ({0}) (a separate MD approval was not required)".format(dh_by_name)
			if doc.get("dept_head_approved_by")
			else "approved"
		),
		"md_intro": (
			"has been approved by the Department Head ({0}) and is now awaiting your approval".format(dh_by_name)
			if doc.get("dept_head_approved_by")
			else "has been submitted. The employee's Department Head is also an MD (or the employee reports directly to the MD), "
			     "so there is no separate Department Head approval - it is now awaiting your approval"
		),
		"recent_leave_count": _recent_leave_days_count(employee_doc.name, doc.creation, exclude_name=doc.name),
		"recent_leave_after_count": _recent_leave_days_count(employee_doc.name, doc.creation, exclude_name=doc.name, after=True),
		"recent_leave_window_date": _fmt_dmy(doc.creation),
	}


def _hrms_sender_email():
	"""The dedicated 'HRMS' Email Account's address (hrmsjewipl@gmail.com) - every
	HRMS mobile-app email (Leave / Late-Early / Regularization / Cancellation) must
	always go from THIS account specifically, regardless of whatever Email Account
	is marked Default Outgoing site-wide (other apps - fuel approval, PO/GRN
	approval, etc. - rely on that site default for their own mail and must not be
	affected by HRMS's choice of sender). Falls back to None (site default) only if
	the HRMS account has been renamed/removed, so mail never silently stops."""
	return frappe.db.get_value("Email Account", "HRMS", "email_id", cache=True)


def _send_template_email(recipients, template_name, ctx, doc, attachments=None, subject_prefix="", banner_html=""):
	"""Render an Email Template by name with ctx and send it, tagged against whatever
	doctype `doc` actually is (Leave Application, JEW Late Early Application, ...).
	`attachments`, when given, is passed straight through to frappe.sendmail (e.g.
	[{"fid": file_doc_name}]) so the approver's email carries the file itself
	(a medical certificate, say) instead of only a link into the app. Best-effort."""
	recipients = sorted({r for r in (recipients or []) if r and "@" in r})
	if not recipients:
		return
	try:
		tmpl = frappe.db.get_value("Email Template", template_name, ["subject", "response"], as_dict=True)
		if not tmpl:
			return
		subject = (subject_prefix or "") + frappe.render_template(tmpl.subject, ctx)
		message = (banner_html or "") + frappe.render_template(tmpl.response, ctx)
		frappe.sendmail(recipients=recipients, subject=subject, message=message,
		                sender=_hrms_sender_email(),
		                reference_doctype=doc.doctype, reference_name=doc.name,
		                attachments=attachments or None)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS template email failed ({0})".format(template_name))


# ---- Approver notifications carry the whole request, and the app shows each request's live status ------------------
APPROVAL_REF_DOCTYPES = ("Leave Application", "Attendance Request", "JEW Late Early Application", "JEW Attendance Regularization")


def _clock_hm(value):
	"""'9:30:00' / timedelta / datetime -> '09:30' ('' when empty)."""
	if not value:
		return ""
	if isinstance(value, datetime):
		return value.strftime("%H:%M")
	parts = str(value).split(" ")[-1].split(":")
	try:
		return "%02d:%s" % (int(parts[0]), parts[1][:2])
	except Exception:
		return str(value)


def _approval_details(doc, employee_doc, pending_with="", show_employee=True, show_decision=False):
	"""Multi-line text with everything an approver needs to decide from the notification itself: who (ID, designation,
	department, project), what was asked, dates / time, days, half day, reason, applied on, and whose approval it is
	waiting for. Used for the mobile app's notification list (JEW HRMS Notification). show_employee=False leaves out the
	"who" lines (the employee reading about their own request); show_decision adds who approved / rejected and their
	remarks. Never raises."""
	import re
	try:
		def emp(field):
			v = employee_doc.get(field) if employee_doc else None
			if v is None and employee_doc and employee_doc.get("name"):
				v = frappe.db.get_value("Employee", employee_doc.get("name"), field)
			return v or ""

		def clean(v):
			return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(v or ""))).strip() or "-"

		def span(a, b):
			return _fmt_dmy(a) if getdate(a) == getdate(b) else "{0} to {1}".format(_fmt_dmy(a), _fmt_dmy(b))

		def ndays(n):
			n = flt(n)
			return "{0} day{1}".format(("%g" % n), "" if n == 1 else "s")

		eid = emp("name") or doc.get("employee")
		lines = []
		if show_employee:
			lines.append("Employee: {0} ({1})".format(emp("employee_name") or doc.get("employee_name") or eid, eid))
			proj = emp("custom_project") if frappe.db.has_column("Employee", "custom_project") else ""
			proj = (frappe.db.get_value("Project", proj, "project_name") or proj) if proj else ""
			role = " · ".join(x for x in (emp("designation"), emp("department"), proj) if x)
			if role:
				lines.append(role)
		dt = doc.doctype
		if dt == "Leave Application":
			half = cint(doc.get("half_day"))
			days = 0.5 if half and getdate(doc.from_date) == getdate(doc.to_date) else (doc.get("total_leave_days") or date_diff(doc.to_date, doc.from_date) + 1)
			lines += ["Leave: {0}".format(doc.leave_type or "-"), "Dates: {0} ({1})".format(span(doc.from_date, doc.to_date), ndays(days))]
			if half:
				lines.append("Half day: {0}{1}".format(_fmt_dmy(doc.get("half_day_date") or doc.from_date),
				                                       " ({0})".format(doc.get("custom_half_day_type")) if doc.get("custom_half_day_type") else ""))
			lines.append("Reason: " + clean(doc.get("description")))
			try:
				# same count as the approval e-mail: approved leave in the 15 days before the application was made
				lines.append("Leave taken in the last 15 days: {0}".format(ndays(_recent_leave_days_count(eid, doc.creation or doc.from_date, exclude_name=doc.name))))
			except Exception:
				pass
			if doc.get("attachment"):
				lines.append("Attachment: yes (open it in the e-mail or the app)")
		elif dt == "Attendance Request":
			lines += ["Request: On Duty", "Dates: {0} ({1})".format(span(doc.from_date, doc.to_date), ndays(date_diff(doc.to_date, doc.from_date) + 1))]
			if cint(doc.get("half_day")):
				lines.append("Half day: {0}{1}".format(_fmt_dmy(doc.get("half_day_date") or doc.from_date),
				                                       " ({0})".format(doc.get("custom_half_day_type")) if doc.get("custom_half_day_type") else ""))
			lines.append("Details: " + clean(doc.get("explanation")))
		elif dt == "JEW Late Early Application":
			late = doc.get("application_type") == "Late Coming"
			lines += ["Request: {0}".format(doc.get("application_type") or "-"), "Date: " + _fmt_dmy(doc.get("application_date"))]
			if doc.get("expected_time"):
				lines.append(("Will arrive at: " if late else "Will leave at: ") + _clock_hm(doc.get("expected_time")))
			if doc.get("shift_name"):
				lines.append("Shift: " + str(doc.get("shift_name")))
			lines.append("Reason: " + clean(doc.get("reason")))
		elif dt == "JEW Attendance Regularization":
			lines += ["Request: Attendance regularization - {0}".format(doc.get("issue_type") or "-"), "Date: " + _fmt_dmy(doc.get("attendance_date"))]
			if doc.get("in_time") or doc.get("out_time"):
				lines.append("Punches: IN {0} · OUT {1}".format(_clock_hm(doc.get("in_time")) or "-", _clock_hm(doc.get("out_time")) or "-"))
			if flt(doc.get("working_hours")):
				lines.append("Working hours: {0:.1f}".format(flt(doc.get("working_hours"))))
			rem = str(doc.get("remarks") or "")
			emp_reason = _employee_reason_of(rem)
			other = " ".join(l for l in rem.splitlines() if l.strip() and not l.startswith(EMPLOYEE_REASON_PREFIX)).strip()
			lines.append("Reason: " + clean(emp_reason or other))
			if emp_reason and other:
				lines.append("Note: " + clean(other))
		if doc.get("creation"):
			lines.append("Applied on: " + get_datetime(doc.creation).strftime("%d/%m/%Y %H:%M"))
		if show_decision:
			def by(user, on=None):
				return (_user_display_name(user) or user) + (" on " + get_datetime(on).strftime("%d/%m/%Y %H:%M") if on else "")
			if dt == "Leave Application":
				if doc.get("dept_head_approved_by"):
					lines.append("Dept Head approved: " + by(doc.get("dept_head_approved_by"), doc.get("dept_head_approved_on")))
				if doc.get("owner_approved_by"):
					lines.append("MD approved: " + by(doc.get("owner_approved_by"), doc.get("owner_approved_on")))
				if doc.get("rejected_by"):
					lines.append("Rejected by: " + by(doc.get("rejected_by"), doc.get("rejection_date")))
			elif dt == "Attendance Request":
				if doc.get("jew_od_remarks"):
					lines.append("Approver remarks: " + clean(doc.get("jew_od_remarks")))
			elif dt == "JEW Late Early Application":
				if doc.get("dept_head_approved_by"):
					lines.append("Dept Head approved: " + by(doc.get("dept_head_approved_by"), doc.get("dept_head_approved_on")))
				if doc.get("hr_approved_by"):
					lines.append("HR approved: " + by(doc.get("hr_approved_by"), doc.get("hr_approved_on")))
				if doc.get("remarks"):
					lines.append("Approver remarks: " + clean(doc.get("remarks")))
				if doc.get("status") == "Cancelled" and doc.get("jew_cancel_reason"):
					lines.append("Cancelled: " + clean(doc.get("jew_cancel_reason")))
			elif dt == "JEW Attendance Regularization":
				if doc.get("approved_by"):
					lines.append("Decided by: " + by(doc.get("approved_by")))
		if pending_with:
			lines.append("Pending: " + pending_with)
		return "\n".join(lines)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS approval details text failed")
		return "{0} {1} - pending {2}".format(doc.doctype, doc.name, pending_with or "approval")


def _reason_tail(text, limit=160):
	"""' Reason: ...' for a one-line Desk bell message ('' when there is no reason)."""
	import re
	t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(text or ""))).strip()
	if not t:
		return ""
	return " Reason: " + (t if len(t) <= limit else t[:limit - 1] + "…")


def _names_text(emails, limit=2):
	"""'Bharat Jha' / 'A, B +2' - full names for approver e-mails / user ids ('' when none)."""
	names = []
	for e in (emails or []):
		if not e:
			continue
		n = frappe.db.get_value("User", {"email": e}, "full_name") or frappe.db.get_value("User", e, "full_name") or str(e).split("@")[0]
		if n not in names:
			names.append(n)
	if not names:
		return ""
	return ", ".join(names[:limit]) + (" +{0}".format(len(names) - limit) if len(names) > limit else "")


def _pending_with_text(doctype, row, employee_doc=None):
	"""Whose approval a request waits for NOW - 'Bharat Jha (Department Head)', 'Aditya Surana (MD)', 'Kavita Kochle (HR)'.
	'' once it is decided. `row` may be a document or a get_list row. Never raises."""
	try:
		employee_doc = employee_doc or frappe.get_doc("Employee", row.get("employee"))
		name = row.get("name")
		sole = _sole_approver(employee_doc.name, name)
		if doctype == "Leave Application":
			if cint(row.get("docstatus")) == 2 or str(row.get("status")) in ("Approved", "Rejected", "Cancelled"):
				return ""
			st = row.get("jew_hrms_approval_status") or APPROVAL_STATUSES["pending_hr"]
			label = {APPROVAL_STATUSES["pending_dept_head"]: "Department Head", APPROVAL_STATUSES["pending_md"]: "MD",
			         APPROVAL_STATUSES["pending_hr"]: "HR", APPROVAL_STATUSES["pending_admin"]: "HR"}.get(st)
			if not label:
				return ""
			who = _names_text(_stage_approver_emails(st, employee_doc, name))
		elif doctype == "JEW Late Early Application":
			if row.get("status") == "Pending":
				label, who = "Department Head", _names_text([sole] if sole else [_employee_dept_head_email(employee_doc)])
			elif row.get("status") == "Pending HR":
				label, who = "HR", _names_text([sole] if sole else _hr_emails())
			else:
				return ""
		elif doctype == "Attendance Request":
			st = row.get("jew_od_status")
			if cint(row.get("docstatus")) != 0 or st not in ("Pending Dept Head", "Pending"):
				return ""
			np = _od_np26_employee(employee_doc.name)
			label = "Department Head" if st == "Pending Dept Head" or (not np and _od_final_dept_head(employee_doc)) else ("On Duty approver" if np else "final approval")
			who = _names_text(_od_stage_recipients(frappe._dict({"jew_od_status": st}), employee_doc))
		elif doctype == "JEW Attendance Regularization":
			if (row.get("status") or "Pending") != "Pending":
				return ""
			label, who = "HR", _names_text([sole] if sole else _hr_emails())
		else:
			return ""
		if sole:
			label = "approver"
		return "{0} ({1})".format(who, label) if who else label
	except Exception:
		return ""


def _my_approvers(employee_doc):
	"""Who decides this employee's requests - for the Profile screen and the request forms."""
	try:
		sole = _sole_approver(employee_doc.name)
		if sole:
			n = _names_text([sole])
			return {"dept_head": n, "leave": n, "late_early": n, "on_duty": n, "regularization": n, "sole": 1}
		dh = _employee_dept_head_email(employee_doc)
		dh_name = _names_text([dh]) if dh else ""
		hr = _names_text(_hr_emails(), 2)
		md = _names_text(_md_emails(), 1)
		dh_is_md = bool(dh) and dh.lower() in {e.lower() for e in _md_emails()}
		direct = _bool(employee_doc.get("custom_reports_direct_to_owner")) or not dh
		first = (dh_name + " (MD)") if dh_is_md else (md + " (MD)" if direct else dh_name)
		od = _names_text(_od_approver_emails()) if _od_np26_employee(employee_doc.name) else (
			dh_name if _od_final_dept_head(employee_doc) else " → ".join(x for x in (dh_name, "HR") if x))
		return {
			"dept_head": dh_name, "md": md, "hr": hr,
			"leave": " → ".join(x for x in (first, "" if (dh_is_md or direct) else "MD", "HR") if x),
			"late_early": " → ".join(x for x in (dh_name or md, "HR") if x),
			"on_duty": od,
			"regularization": "HR" + (" (" + hr + ")" if hr else ""),
		}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS my approvers failed")
		return {}


def _hod_emails_for(employee_doc):
	"""The employee's Department Head + every HOD whose projects (site_config jew_hod_projects / jew_punch_audit_user_projects)
	include the employee's project - the people who should hear about this person's attendance requests."""
	out = []
	dh = _employee_dept_head_email(employee_doc)
	if dh:
		out.append(dh)
	proj = employee_doc.get("custom_project")
	if proj:
		users = {}
		for key in ("jew_hod_projects", "jew_punch_audit_user_projects"):
			m = frappe.conf.get(key) or {}
			if isinstance(m, dict):
				for u, v in m.items():
					users.setdefault(str(u).lower(), [str(x) for x in (v if isinstance(v, (list, tuple)) else [v])])
		for u, projects in users.items():
			if proj in projects:
				out.append(frappe.db.get_value("User", u, "email") or u)
	seen, uniq = set(), []
	for e in out:
		if e and e.lower() not in seen:
			seen.add(e.lower())
			uniq.append(e)
	return uniq


def _notify_approver_employees(recipients, doc, title, message):
	"""The mobile app's notification list (JEW HRMS Notification) for every approver e-mail that belongs to an employee.
	Best-effort, one row per employee."""
	seen = set()
	for r in (recipients or []):
		if not r:
			continue
		try:
			emp = frappe.db.get_value("Employee", {"user_id": r}, "name")
			if not emp:
				u = frappe.db.get_value("User", {"email": r}, "name")
				if u:
					emp = frappe.db.get_value("Employee", {"user_id": u}, "name")
			if emp and emp not in seen:
				seen.add(emp)
				_safe_insert_notification(emp, title, message, "Info", doc.doctype, doc.name)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS approver app notification failed")


def _approval_ref_states(items):
	"""(doctype, name) -> (label, tone) - the CURRENT state of each request a notification points to, so the app can show
	Approved / Rejected / Cancelled / Pending with ... on it (an approval request someone already decided no longer looks open)."""
	from collections import defaultdict
	by = defaultdict(set)
	for n in items:
		if n.get("reference_doctype") in APPROVAL_REF_DOCTYPES and n.get("reference_name"):
			by[n["reference_doctype"]].add(n["reference_name"])
	out = {}
	try:
		names = tuple(by.get("Leave Application") or ())
		if names:
			for r in frappe.db.sql("""select name, status, docstatus, ifnull(jew_hrms_approval_status, '') st from `tabLeave Application`
					where name in %s""", [names], as_dict=True):
				if r.docstatus == 2 or r.status == "Cancelled":
					s = ("Cancelled", "mut")
				elif r.status == "Rejected" or r.st == "Rejected":
					s = ("Rejected", "err")
				elif r.status == "Approved" and r.docstatus == 1:
					s = ("Approved", "ok")
				else:
					s = (r.st or "Pending", "pend")
				out[("Leave Application", r.name)] = s
		names = tuple(by.get("Attendance Request") or ())
		if names:
			for r in frappe.db.sql("""select name, docstatus, ifnull(jew_od_status, '') st from `tabAttendance Request` where name in %s""", [names], as_dict=True):
				s = (("Approved", "ok") if r.docstatus == 1 else ("Cancelled", "mut") if r.docstatus == 2 else ("Rejected", "err") if r.st == "Rejected"
				     else ("Pending Dept Head approval", "pend") if r.st == "Pending Dept Head" else ("Pending final approval", "pend"))
				out[("Attendance Request", r.name)] = s
		names = tuple(by.get("JEW Late Early Application") or ())
		if names:
			for r in frappe.db.sql("""select name, status from `tabJEW Late Early Application` where name in %s""", [names], as_dict=True):
				s = {"Approved": ("Approved", "ok"), "Rejected": ("Rejected", "err"), "Cancelled": ("Cancelled", "mut"),
				     "Pending HR": ("Pending HR approval", "pend")}.get(r.status, ("Pending Dept Head approval", "pend"))
				out[("JEW Late Early Application", r.name)] = s
		names = tuple(by.get("JEW Attendance Regularization") or ())
		if names:
			for r in frappe.db.sql("""select name, status from `tabJEW Attendance Regularization` where name in %s""", [names], as_dict=True):
				st = r.status or "Pending"
				out[("JEW Attendance Regularization", r.name)] = (("Pending", "pend") if st == "Pending" else ("Rejected", "err") if st == "Rejected"
				                                                  else (st.replace("Approved as Present", "Approved (Present)"), "ok"))
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS notification status lookup failed")
	return out


def _approval_ref_details(items, viewer_employee=None):
	"""(doctype, name) -> the full request text (what, dates / time, reason, applied on, who approved / rejected) for every
	leave / on duty / late-early / regularization the notifications point to, read from the request as it is NOW - so even
	the short or older notifications ("Regularization pending", "Late/Early application updated") show everything.
	The "Employee:" lines are left out when the reader is that employee. Best-effort."""
	out, emps = {}, {}
	refs = {(n.get("reference_doctype"), n.get("reference_name")) for n in items
	        if n.get("reference_doctype") in APPROVAL_REF_DOCTYPES and n.get("reference_name")}
	for dt, name in refs:
		try:
			if not frappe.db.exists(dt, name):
				continue
			doc = frappe.get_doc(dt, name)
			if doc.get("employee") not in emps:
				emps[doc.get("employee")] = frappe.get_doc("Employee", doc.get("employee")) if doc.get("employee") else None
			out[(dt, name)] = _approval_details(doc, emps[doc.get("employee")], _pending_with_text(dt, doc, emps[doc.get("employee")]),
			                                   show_employee=doc.get("employee") != viewer_employee, show_decision=True)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS notification details failed")
	return out


def _desk_bell_notify(recipients, doc, message):
	"""Push a real Frappe 'Notification Log' entry (Desk's own top-right bell) to
	each recipient - independent of email delivery, so an SMTP hiccup never leaves
	an approver with zero signal. Factored out of _notify_approvers_inapp so every
	HRMS approval-request path (Late/Early stage requests, Attendance
	Regularization requests - not just Leave stage requests and cancellations)
	can show up in ERP's own Notification bell, not only via email. Best-effort."""
	recipients = sorted({r for r in (recipients or []) if r and "@" in r})
	if not recipients:
		return
	try:
		from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification
		enqueue_create_notification(recipients, {
			"type": "Alert", "document_type": doc.doctype, "document_name": doc.name, "subject": message,
		})
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS Desk bell notification failed")


def _notify_approvers_inapp(recipients, doc, employee_doc, status):
	"""Notify each stage approver in-app two ways, independent of whether the email
	in _send_stage_request_email actually got delivered (SMTP/quota failures must
	never leave an approver with zero signal that a leave is waiting on them):
	  1. The custom "JEW HRMS Notification" bell inside the mobile app (unchanged).
	  2. A real Frappe "Notification Log" entry, so it also shows in Desk's own
	     top-right bell for anyone who works from Desk rather than the mobile app.
	Both are synchronous inserts (not routed through the email queue), so a Gmail
	daily-limit error or any other SMTP failure has no effect on either. Best-effort."""
	stage_label = {
		APPROVAL_STATUSES["pending_dept_head"]: "Department Head",
		APPROVAL_STATUSES["pending_md"]: "MD",
		APPROVAL_STATUSES["pending_hr"]: "HR",
		APPROVAL_STATUSES["pending_admin"]: "HR",
	}.get(status, "")
	msg = "{0} applied for {1} ({2} to {3}) — pending your {4} approval.".format(
		employee_doc.employee_name or employee_doc.name, doc.leave_type,
		_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date), stage_label).replace("  ", " ").strip()

	desk_user_emails = sorted({r for r in (recipients or []) if r and "@" in r})
	if desk_user_emails:
		try:
			from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification
			enqueue_create_notification(desk_user_emails, {
				"type": "Alert",
				"document_type": doc.doctype,
				"document_name": doc.name,
				"subject": msg + _reason_tail(doc.get("description")),
			})
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS Desk bell notification failed")

	# the app's notification list gets the whole leave (who, type, dates, days, half day, reason, recent leave, applied on)
	_notify_approver_employees(recipients, doc, "Leave approval needed",
	                           _approval_details(doc, employee_doc, "your {0} approval".format(stage_label) if stage_label else "your approval"))


def _leave_attachment_for_email(doc):
	"""Leave Application.attachment is a private-file URL - resolve it to the
	File doctype's own name so it can be passed to frappe.sendmail(attachments=...)
	and actually ride along in the approver's email, not just be a link back into
	the app that only the applicant has permission to open."""
	if not doc.get("attachment"):
		return None
	file_name = frappe.db.get_value("File", {"file_url": doc.attachment}, "name")
	return [{"fid": file_name}] if file_name else None


def _send_stage_request_email(doc, employee_doc, status, ctx, reminder_days=None):
	"""Email the approver for `status` with one-click Approve/Reject/View token links,
	and drop an in-app (bell) notification for approvers who are employees."""
	recipients = _stage_approver_emails(status, employee_doc, name=doc.name)
	if not recipients:
		return
	token = _generate_email_action_token(doc, _stage_approver_user(status, employee_doc, name=doc.name))
	site = frappe.utils.get_url()
	c = dict(ctx)
	c["approve_link"] = "{0}/leave_email_action?token={1}&action=approve".format(site, token)
	c["reject_link"] = "{0}/leave_email_action?token={1}&action=reject".format(site, token)
	c["leave_application_link"] = "{0}/leave_email_action?token={1}&action=view".format(site, token)
	if doc.get("attachment"):
		c["attachment_view_link"] = "{0}/api/method/jew_hrms_mobile.api.view_leave_attachment?token={1}".format(site, token)
	tmpl = {
		APPROVAL_STATUSES["pending_dept_head"]: "Leave - Dept Head Approval Request",
		APPROVAL_STATUSES["pending_md"]: "Leave - MD Approval Request",
		APPROVAL_STATUSES["pending_hr"]: "Leave - HR Final Approval Request",
		APPROVAL_STATUSES["pending_admin"]: "Leave - HR Final Approval Request",
	}.get(status)
	if tmpl:
		prefix, banner = "", ""
		if reminder_days is not None:
			# Reminder = the very same mail as the original request (same template, buttons, 15-day lines, attachment),
			# with a "Reminder" subject prefix and one line on top.
			prefix = "Reminder ({0} day(s) pending): ".format(reminder_days)
			banner = (
				"<p style=\"background:#fff4d6;border-left:4px solid #e0a100;padding:8px 12px;margin:0 0 14px 0;\">"
				"<strong>Reminder:</strong> this leave application is still waiting for your <strong>{0}</strong> approval "
				"({1} day(s) pending). It is NOT approved automatically. You will get this reminder every {2} days until you "
				"approve or reject it.</p>"
			).format(_leave_stage_label(status), reminder_days, cint(_hr_rule("appr.remind", LEAVE_REMINDER_EVERY_DAYS)))
		_send_template_email(recipients, tmpl, c, doc, attachments=_leave_attachment_for_email(doc), subject_prefix=prefix, banner_html=banner)
	if reminder_days is None:
		_notify_approvers_inapp(recipients, doc, employee_doc, status)


@frappe.whitelist(allow_guest=True)
def view_leave_attachment(token=None):
	"""Guest-accessible, token-gated (same one-click scheme as the email
	Approve/Reject/View links) endpoint so a Dept Head/MD/HR reading the
	approval-request email can open the attachment straight from the email on
	any device, no login needed. This is the reliable fallback for whenever the
	raw MIME attachment itself doesn't make it into the inbox (mail gateway
	strips attachments, size limits, or the attachment was added later via an
	edit that never re-sent the email) - the link always reflects the leave's
	CURRENT attachment, not a snapshot from when the email was sent."""
	doc, error = _validate_email_action_token(token, "view")
	if not doc:
		frappe.throw(error or _("This link is not valid."), frappe.DoesNotExistError)
	if not doc.get("attachment"):
		frappe.throw(_("This leave application has no attachment."), frappe.DoesNotExistError)
	file_row = frappe.db.get_value("File", {"file_url": doc.attachment}, ["name", "file_name"], as_dict=True)
	if not file_row:
		frappe.throw(_("Attachment file not found."), frappe.DoesNotExistError)
	file_doc = frappe.get_doc("File", file_row.name)
	frappe.local.response["filename"] = file_doc.file_name
	frappe.local.response["filecontent"] = file_doc.get_content()
	frappe.local.response["type"] = "download"
	frappe.local.response["display_content_as"] = "inline"


def _notify_dept_head_stage_progress(doc, employee_doc, level_label, approver_name, next_status=None, final=False):
	"""Keep the employee's Department Head informed: every time a stage of one of their reports' leave applications
	is approved (MD, HR final - and a Department Head stage approved by someone else), the Department Head gets an
	in-app notification (Desk bell linked to the Leave Application + the mobile app's notification list) saying which
	stage was approved and what comes next. In-app only - no e-mail, so it does not add to the mail volume. The
	Department Head is not notified about an approval they gave themselves. Best-effort: never breaks the approval."""
	try:
		dh = _employee_dept_head_email(employee_doc)
		if not dh or dh == frappe.session.user:
			return
		emp_name = employee_doc.get("employee_name") or employee_doc.name
		if doc.from_date == doc.to_date:
			dates = _fmt_dmy(doc.from_date)
		else:
			dates = "{0} to {1}".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date))
		who = " ({0})".format(approver_name) if approver_name else ""
		if final:
			tail = "Final approval is done - the leave is Approved."
		elif next_status:
			tail = "Now: {0}.".format(next_status)
		else:
			tail = ""
		message = "{emp}'s {lt} ({dates}) was approved by {level}{who}. {tail}".format(
			emp=emp_name, lt=doc.leave_type or "leave", dates=dates, level=level_label, who=who, tail=tail).strip()
		_desk_bell_notify([dh], doc, message)
		dh_emp = frappe.db.get_value("Employee", {"user_id": dh}, "name")
		if dh_emp:
			_safe_insert_notification(dh_emp, "Leave approved by {0}: {1}".format(level_label, emp_name), message, "Info", "Leave Application", doc.name)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS Department Head stage-progress notification failed")


def _notify_stage_advance(doc, employee_doc, level_label, approver_name, next_status):
	"""After a stage is approved: notify the applicant + email the next approver (with buttons)."""
	ctx = _leave_email_context(doc, employee_doc)
	appl = _applicant_email(employee_doc)
	if appl:
		if level_label == "Department Head":
			_send_template_email([appl], "Leave - Employee Notified After Dept Head Approval", ctx, doc)
		elif level_label == "MD":
			_send_template_email([appl], "Leave - Employee Notified After MD Approval", ctx, doc)
	_send_stage_request_email(doc, employee_doc, next_status, ctx)
	_safe_insert_notification(doc.employee, "Leave approved by {0}".format(level_label),
	                          "Now {0}.".format(next_status), "Info", "Leave Application", doc.name)
	_notify_dept_head_stage_progress(doc, employee_doc, level_label, approver_name, next_status=next_status)


def _notify_final_approval(doc, employee_doc, approver_name):
	ctx = _leave_email_context(doc, employee_doc)
	appl = _applicant_email(employee_doc)
	if appl:
		_send_template_email([appl], "Leave - Employee Final Approval", ctx, doc)
	_safe_insert_notification(doc.employee, "Leave approved", "Your leave request is approved.", "Info", "Leave Application", doc.name)
	_notify_dept_head_stage_progress(doc, employee_doc, "HR (final)", approver_name, final=True)


def _notify_rejection(doc, employee_doc, level_label, remarks):
	ctx = _leave_email_context(doc, employee_doc)
	ctx.update({
		"rejection_level": level_label,
		"rejected_by_name": _user_display_name(doc.get("rejected_by") or frappe.session.user),
		"rejection_date": frappe.utils.format_datetime(doc.get("rejection_date")) if doc.get("rejection_date") else frappe.utils.format_datetime(now_datetime()),
		"rejection_reason": remarks or "-",
		"rejection_status": doc.get("jew_hrms_approval_status") or "Rejected",
	})
	appl = _applicant_email(employee_doc)
	if appl:
		_send_template_email([appl], "Leave - Employee Rejection", ctx, doc)
	_safe_insert_notification(doc.employee, "Leave rejected", remarks, "Warning", "Leave Application", doc.name)


@frappe.whitelist(allow_guest=True)
def confirm_leave_email_action(token=None, action=None, remarks=None, csrf_token=None):
	"""POST target of the leave_email_action page (one-click email Approve/Reject).
	Runs as the token's intended approver, reusing approve_leave/reject_leave (so the
	full stage machine + next-stage emails fire). Redirects back to a result page."""
	from urllib.parse import urlencode
	def _redirect(**params):
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = "/leave_email_action?" + urlencode({k: v for k, v in params.items() if v not in (None, "")})
	doc, error = _validate_email_action_token(token, action)
	if not doc:
		return _redirect(done=1, ok=0, msg=error or "This link is not valid.")
	if action == "reject" and not (remarks and str(remarks).strip()):
		return _redirect(action="reject", token=token, missing_remarks=1)
	acting_user = doc.get("email_action_token_user") or frappe.session.user
	orig_user = frappe.session.user
	try:
		frappe.set_user(acting_user)
		if action == "approve":
			res = approve_leave(name=doc.name)
		elif action == "reject":
			res = reject_leave(name=doc.name, remarks=remarks)
		else:
			res = {"ok": False, "message": "Unknown action."}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS confirm_leave_email_action failed")
		res = {"ok": False, "message": "Could not complete this action."}
	finally:
		frappe.set_user(orig_user)
	ok = bool(res.get("ok"))
	return _redirect(done=1, ok=1 if ok else 0, msg=res.get("message") or ("Done." if ok else "Could not complete this action."))


def set_initial_leave_approval_stage(doc, method=None):
	"""before_insert hook (hooks.py): stamp the initial approval stage (Department
	Head, or MD when dept-head is skipped) on a new Leave Application. Idempotent —
	apply_leave pre-sets it for mobile leaves; this covers Desk-created ones too.
	Best-effort: never blocks the insert."""
	try:
		if not doc.meta.has_field("jew_hrms_approval_status"):
			return
		current = doc.get("jew_hrms_approval_status")
		if not current or current == APPROVAL_STATUSES.get("draft"):
			emp = frappe.get_doc("Employee", doc.employee) if doc.get("employee") else None
			status, level = _initial_leave_stage(emp, doc.get("from_date")) if emp else (APPROVAL_STATUSES["pending_md"], LEAVE_LEVELS["md"])
			doc.jew_hrms_approval_status = status
			_set_if_has(doc, "current_approval_level", level)
			if status == APPROVAL_STATUSES["pending_md"]:
				_set_if_has(doc, "owner_stage_started_on", now_datetime())
		if not doc.get("status"):
			doc.status = "Open"
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS set_initial_leave_approval_stage failed")


def send_initial_leave_stage_email(doc, method=None):
	"""after_insert hook (hooks.py): email the APPLICANT (submission confirmation) +
	the first-stage approver (Dept Head or MD) with one-click Approve/Reject buttons,
	using the Leave Email Templates. Also drops a Desk bell notification for the
	applicant, since the email above goes through the async Email Queue and can
	silently fail later (e.g. an SMTP daily-limit error) with no way to know that at
	insert time - the applicant should still see, right in Desk, that the leave
	really was submitted, independent of whatever happens to the email. Best-effort
	— never breaks insert."""
	try:
		if not doc.get("employee"):
			return
		if doc.flags.get("jew_cancel_split") or doc.get("jew_cancel_split_from"):
			return   # the already-approved rest of a partly cancelled leave - not a new application, nobody is asked anything
		employee_doc = frappe.get_doc("Employee", doc.employee)
		status = _leave_approval_status(doc)
		ctx = _leave_email_context(doc, employee_doc)
		appl = _applicant_email(employee_doc)
		if appl:
			_send_template_email([appl], "Leave - Employee Submission Confirmation", ctx, doc)
			try:
				from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification
				enqueue_create_notification([appl], {
					"type": "Alert",
					"document_type": doc.doctype,
					"document_name": doc.name,
					"subject": "Your {0} application ({1} to {2}) has been submitted.".format(
						doc.leave_type, _fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date)),
				})
			except Exception:
				frappe.log_error(frappe.get_traceback(), "JEW HRMS applicant Desk bell notification failed")
		_send_stage_request_email(doc, employee_doc, status, ctx)
		_notify_hr_leave_applied(doc, employee_doc, status)
		_notify_dept_head_leave_applied(doc, employee_doc, status)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS send_initial_leave_stage_email failed")


def sync_approved_leave_to_salary_slip(doc, method=None):
	"""on_submit hook (hooks.py). Payroll/leave reconciliation is handled by standard
	HRMS; this stub exists so the hook resolves and leave submission/approval is not
	blocked. Extend here if a custom Salary Slip sync is required."""
	return


def _leave_stage_start(doc, status):
	"""When the leave reached its CURRENT approval stage (older leaves without the stamp fall back)."""
	if status == APPROVAL_STATUSES["pending_dept_head"]:
		return doc.get("dept_head_stage_started_on") or doc.get("creation")
	return doc.get("owner_stage_started_on") or doc.get("modified") or doc.get("creation")


def _last_leave_reminder(doc_name, since):
	"""Creation time of the latest approval reminder logged on this leave during the CURRENT stage."""
	rows = frappe.get_all(
		"Comment",
		filters={"reference_doctype": "Leave Application", "reference_name": doc_name, "comment_type": "Info",
		         "content": ["like", "Approval reminder%"], "creation": [">=", since]},
		fields=["creation"], order_by="creation desc", limit=1,
	)
	return rows[0].creation if rows else None


def _leave_stage_label(status):
	return {APPROVAL_STATUSES["pending_dept_head"]: "Department Head", APPROVAL_STATUSES["pending_md"]: "MD",
	        APPROVAL_STATUSES["pending_hr"]: "HR", APPROVAL_STATUSES["pending_admin"]: "HR"}.get(status, "approver")


def _send_leave_reminder_email(doc, employee_doc, status, days_pending, recipients):
	"""Reminder to the approver of the stage the leave is waiting at. It is the SAME mail as the original approval
	request (same Email Template, Approve / Reject / View buttons, attachment, last/next 15 days leave lines) - only
	the subject starts with "Reminder (N day(s) pending)" and a reminder line sits on top. Issuing the fresh
	one-click links retires the links of the earlier mail. Sent from the HRMS Email Account (_send_template_email)."""
	_send_stage_request_email(doc, employee_doc, status, _leave_email_context(doc, employee_doc), reminder_days=days_pending)


def send_leave_approval_reminders(dry_run=False):
	"""Leaves waiting at ANY approval stage (Department Head, MD or HR) are never approved or forwarded automatically. The
	approver of the stage the leave is waiting at gets a reminder every LEAVE_REMINDER_EVERY_DAYS days (counted from
	the later of the stage start and the previous reminder) until they approve or reject - also when the leave period
	is already over. Every reminder is logged as an 'Approval reminder' comment on the leave (that comment
	is also what keeps the schedule idempotent). Returns the list of reminders sent / due (dry_run sends nothing)."""
	today_d = getdate(today())
	out = []
	for status in (APPROVAL_STATUSES["pending_dept_head"], APPROVAL_STATUSES["pending_md"], APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]):
		names = frappe.get_all("Leave Application", filters={"jew_hrms_approval_status": status, "docstatus": 0}, pluck="name")
		for nm in names:
			try:
				doc = frappe.get_doc("Leave Application", nm)
				start = get_datetime(_leave_stage_start(doc, status))
				if not dry_run and _rules_on():
					_rules_fire("Request still pending (reminder job)", doc.employee, lambda: {
						"pending_days": max(date_diff(today_d, start.date()), 0), "leave_type": doc.leave_type,
						"leave_days": flt(doc.get("total_leave_days"))}, "Leave Application", nm, once_per_day=True)
					frappe.db.commit()
				last = _last_leave_reminder(nm, start)
				base = get_datetime(last) if last else start
				if date_diff(today_d, base.date()) < cint(_hr_rule("appr.remind", LEAVE_REMINDER_EVERY_DAYS)):
					continue
				employee_doc = frappe.get_doc("Employee", doc.employee)
				recipients = _stage_approver_emails(status, employee_doc, name=doc.name)
				if not recipients:
					continue
				days_pending = max(date_diff(today_d, start.date()), 0)
				out.append({"leave": nm, "employee": employee_doc.employee_name, "stage": status, "days_pending": days_pending, "recipients": list(recipients), "last_reminder": str(last) if last else None})
				if dry_run:
					continue
				_send_leave_reminder_email(doc, employee_doc, status, days_pending, recipients)
				_notify_approvers_inapp(recipients, doc, employee_doc, status)
				doc.add_comment("Info", "Approval reminder sent to {0} ({1}, {2} day(s) pending)".format(", ".join(recipients), _leave_stage_label(status), days_pending))
				frappe.db.commit()
			except Exception:
				frappe.db.rollback()
				frappe.log_error(frappe.get_traceback(), "JEW HRMS leave approval reminder failed ({0})".format(nm))
	return out


def auto_approve_stale_owner_leaves():
	"""Daily scheduler hook (hooks.py) - kept under this name only because the scheduled job is registered
	with it. It NO LONGER approves or forwards anything: a leave waits at its current stage (Department Head / MD / HR)
	until that approver acts, and send_leave_approval_reminders() mails them a reminder every 3 days meanwhile."""
	try:
		send_leave_approval_reminders()
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS leave approval reminders failed")


@frappe.whitelist()
def _leave_is_pre_approval(doc):
	"""True while a Leave Application is still Open - a draft (docstatus 0) that is
	pending any approval stage (Department Head, MD or HR) and has not yet reached
	a final state. This is the window during which the applicant may edit their own
	request. Editing stays allowed right through every pending stage, even after an
	earlier stage (Dept Head/MD) has already approved, up until the leave is finally
	Approved / Rejected / Cancelled - at which point it can no longer be edited."""
	if doc.docstatus != 0:
		return False
	status = doc.get("jew_hrms_approval_status") or doc.status
	return status in (
		APPROVAL_STATUSES["pending_dept_head"],
		APPROVAL_STATUSES["pending_md"],
		APPROVAL_STATUSES["pending_hr"],
		APPROVAL_STATUSES["pending_admin"],
	)


def _leave_edit_snapshot(doc):
	"""The editable parts of a Leave Application, in comparable form (used to tell HR what an edit changed)."""
	half = int(doc.get("half_day") or 0)
	return {
		"leave_type": doc.get("leave_type") or "",
		"from_date": getdate(doc.get("from_date")) if doc.get("from_date") else None,
		"to_date": getdate(doc.get("to_date")) if doc.get("to_date") else None,
		"half_day": half,
		"half_day_date": getdate(doc.get("half_day_date")) if (half and doc.get("half_day_date")) else None,
		"half_day_type": (doc.get("custom_half_day_type") or "") if half else "",
		"reason": (doc.get("description") or "").strip(),
		"attachment": doc.get("attachment") or "",
		"total_leave_days": flt(doc.get("total_leave_days") or 0),
	}


def _leave_edit_changes(before, after):
	"""[(label, before_text, after_text)] for every field that really changed - [] when nothing did."""
	def day(v):
		return _fmt_dmy(v) if v else "-"

	def half(snap):
		if not snap["half_day"]:
			return "No"
		bits = [snap["half_day_type"], day(snap["half_day_date"])]
		return "Yes ({0})".format(", ".join(b for b in bits if b and b != "-"))

	def att(snap):
		return (snap["attachment"].rsplit("/", 1)[-1] or "None") if snap["attachment"] else "None"

	rows = []
	if before["leave_type"] != after["leave_type"]:
		rows.append(("Leave type", before["leave_type"] or "-", after["leave_type"] or "-"))
	if before["from_date"] != after["from_date"]:
		rows.append(("From date", day(before["from_date"]), day(after["from_date"])))
	if before["to_date"] != after["to_date"]:
		rows.append(("To date", day(before["to_date"]), day(after["to_date"])))
	if (before["half_day"], before["half_day_date"], before["half_day_type"]) != (after["half_day"], after["half_day_date"], after["half_day_type"]):
		rows.append(("Half day", half(before), half(after)))
	if before["reason"] != after["reason"]:
		rows.append(("Reason", before["reason"] or "-", after["reason"] or "-"))
	if before["attachment"] != after["attachment"]:
		rows.append(("Attachment", att(before), att(after)))
	if rows and before["total_leave_days"] != after["total_leave_days"]:
		rows.append(("Total leave days", "{0:g}".format(before["total_leave_days"]), "{0:g}".format(after["total_leave_days"])))
	return rows


def _notify_hr_leave_updated(doc, before):
	"""E-mail + bell to HR when an EMPLOYEE edits their own leave application, listing exactly what changed
	(before -> after) and the stage the leave is at. Information only; silent when nothing really changed.
	Best-effort - the caller wraps it so an e-mail problem can never undo the edit."""
	changes = _leave_edit_changes(before, _leave_edit_snapshot(doc))
	if not changes:
		return
	recipients = _hr_emails()
	if not recipients:
		return
	employee_doc = frappe.get_doc("Employee", doc.employee)
	emp_name = employee_doc.employee_name or employee_doc.name
	esc = frappe.utils.escape_html
	status = _leave_approval_status(doc) or "-"
	date_range = _fmt_dmy(doc.from_date) if doc.from_date == doc.to_date else "{0} to {1}".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date))
	head = "<tr><th align=\"left\" style=\"padding:4px 14px 4px 0;\">Field</th><th align=\"left\" style=\"padding:4px 14px 4px 0;\">Before</th><th align=\"left\">Now</th></tr>"
	body_rows = "".join(
		"<tr><td style=\"padding:3px 14px 3px 0;color:#64707a;\">{0}</td><td style=\"padding:3px 14px 3px 0;\">{1}</td><td><strong>{2}</strong></td></tr>".format(esc(k), esc(str(b)), esc(str(a)))
		for k, b, a in changes
	)
	message = (
		"<p><strong>{emp}</strong> ({eid}) has <strong>edited</strong> their leave application "
		"<strong>{name}</strong>.</p><table style=\"border-collapse:collapse;\">{head}{rows}</table>"
		"<p style=\"margin-top:12px;\"><strong>Leave type:</strong> {lt}<br><strong>Leave period:</strong> {dates}<br>"
		"<strong>Current status:</strong> {status}</p>"
		"<p style=\"color:#64707a;font-size:12.5px;margin-top:14px;\">Information only - no action needed here. The approval "
		"stages and their approvers are unchanged.</p>"
	).format(emp=esc(emp_name), eid=esc(employee_doc.name), name=esc(doc.name), head=head, rows=body_rows,
	         lt=esc(doc.leave_type or "-"), dates=date_range, status=esc(status))
	frappe.sendmail(
		recipients=recipients,
		subject="Leave application updated: {0} ({1})".format(emp_name, date_range),
		message=message, sender=_hrms_sender_email(), reference_doctype=doc.doctype, reference_name=doc.name,
	)
	_desk_bell_notify(recipients, doc, "{0} edited their leave {1}: {2}".format(emp_name, doc.name, ", ".join(c[0] for c in changes)))


@frappe.whitelist()
def update_leave(name=None, leave_type=None, from_date=None, to_date=None, half_day=0, half_day_date=None, half_day_type=None, reason=None, attachment=None):
	"""Let the applicant correct their own Leave Application (wrong date, leave
	type, forgot the attachment, etc.) while it is still awaiting the FIRST
	approval stage - once a Department Head/MD has acted, editing is blocked and
	the employee must cancel and re-apply instead, so re-running the same
	validations apply_leave() does keeps the two paths consistent."""
	employee = _get_current_employee()
	is_admin = _is_admin()
	if not name or not frappe.db.exists("Leave Application", name):
		return _fail("Leave request not found.", "not_found")
	doc = frappe.get_doc("Leave Application", name)
	if employee and doc.employee != employee.name and not (is_admin and _in_hod_scope(doc.employee)):
		return _fail("You do not have permission.", "permission_denied")
	if not _leave_is_pre_approval(doc) and not is_admin:
		return _fail("This leave has already been reviewed by an approver and can no longer be edited. Please cancel it and apply again.", "not_editable")
	if not all([leave_type, from_date, to_date]):
		return _fail("Leave type, from date and to date are required.", "validation_error")
	if not str(reason or doc.get("description") or "").strip():
		return _fail("Please write the reason for the leave.", "reason_required")
	if not frappe.db.exists("Leave Type", leave_type):
		return _fail("Leave type is not configured. Please contact HR/Admin.", "leave_type_not_configured")
	try:
		from_dt = getdate(from_date)
		to_dt = getdate(to_date)
		half_dt = getdate(half_day_date) if half_day_date else None
	except Exception:
		return _fail("Invalid leave dates.", "validation_error")
	if from_dt > to_dt:
		return _fail("From date cannot be after To date.", "validation_error")
	is_half_day = _bool(half_day)
	if is_half_day and not half_dt:
		return _fail("Half Day Date is required.", "validation_error")
	if half_dt and (half_dt < from_dt or half_dt > to_dt):
		return _fail("Half Day Date must be between From Date and To Date.", "validation_error")
	if is_half_day and from_dt != to_dt:
		return _fail("Half day can only be applied on a single-day leave (From and To must be the same day).", "half_day_multi_day")
	if _leave_overlap_exists(doc.employee, from_dt, to_dt, exclude=doc.name):
		return _fail("Leave dates overlap with an existing leave.", "leave_overlap")
	if not _has_leave_allocation(doc.employee, leave_type, from_dt, to_dt):
		return _fail("Leave allocation not found. Please contact HR.", "leave_allocation_not_found")
	cl_cap_error = _check_casual_monthly_cap(doc.employee, leave_type, from_dt, to_dt, is_half_day, exclude=doc.name)
	if cl_cap_error:
		return cl_cap_error
	before_snapshot = _leave_edit_snapshot(doc)
	doc.leave_type = leave_type
	doc.from_date = from_dt
	doc.to_date = to_dt
	doc.half_day = int(is_half_day)
	if is_half_day:
		_set_if_has(doc, "half_day_date", half_dt)
		_set_if_has(doc, "total_leave_days", 0.5)
		_set_if_has(doc, "custom_half_day_type", half_day_type or "First Half")
	else:
		_set_if_has(doc, "half_day_date", None)
	if reason is not None:
		doc.description = reason
	if attachment is not None and doc.meta.has_field("attachment"):
		doc.attachment = attachment
	doc.save(ignore_permissions=True)
	_link_attachment_to_leave(doc)
	frappe.db.commit()
	# Tell HR what the EMPLOYEE just changed (not when HR/admin edits someone else's leave). Best-effort.
	try:
		if employee and employee.name == doc.employee:
			_notify_hr_leave_updated(doc, before_snapshot)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS leave-edit HR notice failed")
	return _ok({"name": doc.name}, "Leave request updated.")


def _link_attachment_to_leave(doc):
	"""The attachment is uploaded (upload_file) BEFORE the Leave Application exists,
	so the resulting private File record has no attached_to_doctype/name - and
	Frappe's File.has_permission() only allows the file's owner (or, when linked,
	whoever can read attached_to_doctype+name) to view a private file. Without
	this, only the applicant who uploaded it could ever open their own medical
	certificate - the Department Head/MD/HR who actually need to review it would
	get a permission error. Linking the File to this Leave Application makes its
	read access follow leave_application_has_permission (self/dept head/MD/HR),
	the same rule that already governs who can see the leave record itself."""
	if not doc.get("attachment"):
		return
	file_name = frappe.db.get_value("File", {"file_url": doc.attachment}, "name")
	if not file_name:
		return
	frappe.db.set_value("File", file_name, "attached_to_doctype", "Leave Application")
	frappe.db.set_value("File", file_name, "attached_to_name", doc.name)
	frappe.db.set_value("File", file_name, "attached_to_field", "attachment")


CANCEL_REQUEST_STATUSES = {"pending_hr": "Pending HR Approval", "approved": "Approved", "rejected": "Rejected"}


def _hr_role_emails():
	"""Enabled emails of everyone holding the JEW HRMS HR role specifically - the
	ONLY role allowed to decide a cancellation request (self-service cancellation
	of an already-approved Leave/Late-Coming/Early-Going application always needs
	an explicit HR sign-off, never the employee or any other approver)."""
	users = frappe.get_all("Has Role", filters={"role": "JEW HRMS HR", "parenttype": "User"}, pluck="parent")
	emails = []
	for u in set(users):
		if u in ("Administrator", "Guest"):
			continue
		info = frappe.db.get_value("User", u, ["email", "enabled"], as_dict=True)
		if info and info.enabled and info.email and "@" in info.email:
			emails.append(info.email)
	return sorted(set(emails))


def _cancellation_context(doc, employee_doc, application_type, from_dt, to_dt, days, reason, decision=None, remarks=None):
	return {
		"employee_name": employee_doc.employee_name or employee_doc.name,
		"employee_id": employee_doc.name,
		"application_type": application_type,
		"from_date": _fmt_dmy(from_dt) if from_dt else "-",
		"to_date": _fmt_dmy(to_dt) if to_dt else "-",
		"days": days if days is not None else "-",
		"reason": reason or "-",
		"decision": decision or "",
		"remarks": remarks or "-",
		"reference_id": doc.name,
		"company_name": doc.get("company") or employee_doc.get("company") or "Jain Engineering Works (India) Private Limited",
	}


def _notify_hr_of_cancellation_request(doc, employee_doc, application_type, from_dt, to_dt, days, reason):
	"""Email + Desk bell + in-app notification to JEW HRMS HR the moment an
	employee requests cancellation of an already-approved application. Best-effort
	- mirrors the resilience pattern used for leave-stage-request notifications
	elsewhere in this file (never let an SMTP hiccup leave HR with zero signal).
	Also issues a one-click action token so HR can Approve/Reject straight from
	the email (cancellation_email_action page) instead of having to open the app."""
	recipients = _hr_role_emails()
	token = frappe.generate_hash(length=48)
	frappe.db.set_value(doc.doctype, doc.name, "jew_cancel_action_token", token, update_modified=False)
	frappe.db.set_value(doc.doctype, doc.name, "jew_cancel_action_token_expiry", add_to_date(now_datetime(), days=cint(_hr_rule("appr.cancel_link", CANCEL_ACTION_TOKEN_VALIDITY_DAYS))), update_modified=False)
	site = frappe.utils.get_url()
	ctx = _cancellation_context(doc, employee_doc, application_type, from_dt, to_dt, days, reason)
	ctx["approve_link"] = "{0}/cancellation_email_action?token={1}&action=approve".format(site, token)
	ctx["reject_link"] = "{0}/cancellation_email_action?token={1}&action=reject".format(site, token)
	_send_template_email(recipients, "JEW HRMS - Cancellation Request", ctx, doc)
	msg = "{0} requested cancellation of {1} ({2} to {3}, {4} day(s)) - reason: {5}".format(
		employee_doc.employee_name or employee_doc.name, application_type, ctx["from_date"], ctx["to_date"], days, reason or "-")
	if recipients:
		try:
			from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification
			enqueue_create_notification(recipients, {
				"type": "Alert", "document_type": doc.doctype, "document_name": doc.name, "subject": msg,
			})
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS cancellation-request Desk notification failed")
	seen = set()
	for r in recipients:
		emp = frappe.db.get_value("Employee", {"user_id": r}, "name")
		if emp and emp not in seen:
			seen.add(emp)
			_safe_insert_notification(emp, "Cancellation request needs your approval", msg, "Info", doc.doctype, doc.name)


def _notify_cancellation_decision(doc, employee_doc, application_type, decision, remarks, from_dt=None, to_dt=None, days=None, reason=None):
	"""Email + in-app notification to the APPLICANT once HR approves/rejects
	their cancellation request."""
	ctx = _cancellation_context(doc, employee_doc, application_type, from_dt, to_dt, days, reason, decision, remarks)
	appl = _applicant_email(employee_doc)
	if appl:
		_send_template_email([appl], "JEW HRMS - Cancellation Decision", ctx, doc)
	_safe_insert_notification(
		doc.employee, "Cancellation request {0}".format(decision.lower()), remarks or decision,
		"Info" if decision == "Approved" else "Warning", doc.doctype, doc.name,
	)


def _validate_cancellation_action_token(token):
	"""Look up a one-click cancellation-decision token across BOTH doctypes that
	can carry one (Leave Application, JEW Late Early Application). Returns
	(doctype, doc, None) or (None, None, error_message)."""
	if not token:
		return None, None, "Invalid or missing action link."
	doctype = "Leave Application"
	name = frappe.db.get_value(doctype, {"jew_cancel_action_token": token}, "name")
	if not name:
		doctype = "JEW Late Early Application"
		name = frappe.db.get_value(doctype, {"jew_cancel_action_token": token}, "name")
	if not name:
		return None, None, "This link is no longer valid — it may have already been used or expired."
	doc = frappe.get_doc(doctype, name)
	expiry = doc.get("jew_cancel_action_token_expiry")
	if expiry and get_datetime(expiry) < now_datetime():
		return None, None, "This action link has expired."
	if doc.get("jew_cancel_status") != CANCEL_REQUEST_STATUSES["pending_hr"]:
		return None, None, "This cancellation request has already been decided."
	return doctype, doc, None


@frappe.whitelist(allow_guest=True)
def confirm_cancellation_email_action(token=None, action=None, remarks=None, csrf_token=None):
	"""POST target of the cancellation_email_action page (one-click HR
	Approve/Reject on a cancellation request straight from the email). Runs as
	an actual JEW HRMS HR user (so the normal decide_* functions' own strict
	HR-only check is satisfied honestly, not bypassed) - reuses whichever
	decide_leave_cancellation/decide_late_early_cancellation applies, so the
	same balance-restoring/partial-split logic runs regardless of whether HR
	acted from the email or from the app."""
	from urllib.parse import urlencode
	def _redirect(**params):
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = "/cancellation_email_action?" + urlencode({k: v for k, v in params.items() if v not in (None, "")})
	doctype, doc, error = _validate_cancellation_action_token(token)
	if not doc:
		return _redirect(done=1, ok=0, msg=error or "This link is not valid.")
	if action not in ("approve", "reject"):
		return _redirect(done=1, ok=0, msg="Unknown action.")
	if action == "reject" and not (remarks and str(remarks).strip()):
		return _redirect(action="reject", token=token, missing_remarks=1)
	hr_emails = _hr_role_emails()
	hr_user = frappe.db.get_value("User", {"email": hr_emails[0]}, "name") if hr_emails else None
	if not hr_user:
		return _redirect(done=1, ok=0, msg="No HR user is configured to action this request.")
	orig_user = frappe.session.user
	try:
		frappe.set_user(hr_user)
		if doctype == "Leave Application":
			res = decide_leave_cancellation(name=doc.name, action=action, remarks=remarks)
		else:
			res = decide_late_early_cancellation(name=doc.name, action=action, remarks=remarks)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS confirm_cancellation_email_action failed")
		res = {"ok": False, "message": "Could not complete this action."}
	finally:
		frappe.set_user(orig_user)
	ok = bool(res.get("ok"))
	return _redirect(done=1, ok=1 if ok else 0, msg=res.get("message") or ("Done." if ok else "Could not complete this action."))


@frappe.whitelist()
def request_leave_cancellation(name=None, from_date=None, to_date=None, reason=None):
	"""Employee-initiated cancellation REQUEST for an already-APPROVED Leave
	Application - this does NOT cancel anything by itself, only HR can decide it
	(decide_leave_cancellation). Supports a partial date range within the
	original leave (e.g. cancel just 2 of 5 approved days) - decide_leave_cancellation
	splits the remaining days back out into their own approved leave so the
	employee doesn't lose days they never asked to cancel."""
	employee = _get_current_employee()
	if not name or not frappe.db.exists("Leave Application", name):
		return _fail("Leave request not found.", "not_found")
	doc = frappe.get_doc("Leave Application", name)
	if doc.employee != employee.name and not (_is_admin() and _in_hod_scope(doc.employee)):
		return _fail("You do not have permission.", "permission_denied")
	if doc.docstatus != 1 or str(doc.status) != "Approved":
		return _fail("Only an approved leave can have a cancellation requested.", "invalid_status")
	if doc.get("jew_cancel_status") == CANCEL_REQUEST_STATUSES["pending_hr"]:
		return _fail("A cancellation request is already pending for this leave.", "already_pending")
	if not from_date or not to_date or not reason:
		return _fail("From date, to date and reason are required.", "validation_error")
	try:
		from_dt = getdate(from_date)
		to_dt = getdate(to_date)
	except Exception:
		return _fail("Invalid dates.", "validation_error")
	if from_dt > to_dt:
		return _fail("From date cannot be after To date.", "validation_error")
	if from_dt < doc.from_date or to_dt > doc.to_date:
		return _fail(
			"Cancellation dates must be within the approved leave period ({0} to {1}).".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date)),
			"validation_error",
		)
	if bool(doc.get("half_day")):
		if not (from_dt == to_dt == doc.from_date):
			return _fail("This is a half-day leave; cancellation must cover that same single day.", "validation_error")
		cancel_days = 0.5
	else:
		cancel_days = date_diff(to_dt, from_dt) + 1
	doc.jew_cancel_status = CANCEL_REQUEST_STATUSES["pending_hr"]
	doc.jew_cancel_from_date = from_dt
	doc.jew_cancel_to_date = to_dt
	doc.jew_cancel_days = cancel_days
	doc.jew_cancel_reason = reason
	doc.jew_cancel_requested_on = now_datetime()
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	_notify_hr_of_cancellation_request(doc, employee, doc.leave_type, from_dt, to_dt, cancel_days, reason)
	return _ok({"name": doc.name, "whatsapp": _safe_request_whatsapp("leave_cancel_request", doc)}, "Cancellation request sent to HR.")


@frappe.whitelist()
def get_pending_cancellations():
	"""HR-only combined queue: cancellation requests awaiting decision, across
	both Leave Applications and Late/Early Applications."""
	if not _is_workflow_hr():
		# STRICT - the requirement is explicitly "only HR may cancel", not any admin
		# role, so this deliberately does not fall back to _is_admin() the way most
		# other permission checks in this file do.
		return _fail("You do not have permission.", "permission_denied")
	leaves = frappe.get_list(
		"Leave Application",
		filters={"jew_cancel_status": CANCEL_REQUEST_STATUSES["pending_hr"]},
		fields=["name", "employee", "employee_name", "leave_type", "from_date", "to_date",
		        "jew_cancel_from_date", "jew_cancel_to_date", "jew_cancel_days", "jew_cancel_reason", "jew_cancel_requested_on"],
		order_by="jew_cancel_requested_on asc",
		limit_page_length=200,
		ignore_permissions=True,
	)
	for r in leaves:
		r["kind"] = "Leave"
	late_early = frappe.get_list(
		"JEW Late Early Application",
		filters={"jew_cancel_status": CANCEL_REQUEST_STATUSES["pending_hr"]},
		fields=["name", "employee", "employee_name", "application_type", "application_date",
		        "jew_cancel_reason", "jew_cancel_requested_on"],
		order_by="jew_cancel_requested_on asc",
		limit_page_length=200,
		ignore_permissions=True,
	)
	for r in late_early:
		r["kind"] = "Late/Early"
	return _ok({"leaves": leaves, "late_early": late_early})


@frappe.whitelist()
def decide_leave_cancellation(name=None, action=None, remarks=None):
	"""HR-only decision on a pending Leave cancellation request.
	Reject: just marks the request Rejected, leave stays exactly as approved.
	Approve: cancels the original Leave Application (HRMS's own on_cancel
	reverses its leave-ledger entries, restoring the FULL balance), then - if the
	cancelled range was only PART of the original period - re-files the
	remaining, non-cancelled day(s) as a fresh already-Approved Leave Application
	(or two, if the cancelled range was in the middle), so only the actually
	cancelled days are given back and the rest of the employee's leave stands."""
	if not _is_workflow_hr():
		# STRICT - the requirement is explicitly "only HR may cancel", not any admin
		# role, so this deliberately does not fall back to _is_admin() the way most
		# other permission checks in this file do.
		return _fail("You do not have permission.", "permission_denied")
	if not name or not frappe.db.exists("Leave Application", name):
		return _fail("Leave request not found.", "not_found")
	if action not in ("approve", "reject"):
		return _fail("A valid action is required.", "validation_error")
	doc = frappe.get_doc("Leave Application", name)
	if doc.get("jew_cancel_status") != CANCEL_REQUEST_STATUSES["pending_hr"]:
		return _fail("No pending cancellation request on this leave.", "invalid_status")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	cancel_from = getdate(doc.jew_cancel_from_date)
	cancel_to = getdate(doc.jew_cancel_to_date)
	cancel_days = doc.jew_cancel_days
	reason = doc.jew_cancel_reason

	if action == "reject":
		if not remarks:
			return _fail("Remarks are required to reject.", "validation_error")
		doc.jew_cancel_status = CANCEL_REQUEST_STATUSES["rejected"]
		doc.jew_cancel_decided_by = frappe.session.user
		doc.jew_cancel_decided_on = now_datetime()
		doc.jew_cancel_remarks = remarks
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		_notify_cancellation_decision(doc, employee_doc, doc.leave_type, "Rejected", remarks, cancel_from, cancel_to, cancel_days, reason)
		return _ok(message="Cancellation request rejected.")

	original_leave_type = doc.leave_type
	try:
		remainder_names = _execute_leave_cancellation(doc, employee_doc, cancel_from, cancel_to, remarks)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(frappe.get_traceback(), "JEW HRMS decide_leave_cancellation failed")
		return _fail("Unable to process cancellation. Please try again or contact IT.", "setup_incomplete")
	_notify_cancellation_decision(doc, employee_doc, original_leave_type, "Approved", remarks, cancel_from, cancel_to, cancel_days, reason)
	return _ok({"remainder_leaves": remainder_names}, "Cancellation approved.")


def _execute_leave_cancellation(doc, employee_doc, cancel_from, cancel_to, remarks):
	"""Cancel [cancel_from, cancel_to] of an approved leave: cancels the leave (HRMS gives the balance back) and re-files the
	days outside that range as new approved leave(s). Marks the cancellation Approved. Returns the re-filed leave names.
	No commit / rollback here - the caller owns the transaction."""
	original_from, original_to = getdate(doc.from_date), getdate(doc.to_date)
	full_cancel = (cancel_from == original_from and cancel_to == original_to)
	original_leave_type = doc.leave_type
	original_employee = doc.employee
	remainder_names = []
	if True:
		# the caller already checked who may cancel (HR, or the HOD of this employee) - an HOD holds no Desk cancel/submit
		# right on Leave Application, so the framework's own role check is skipped here
		doc.flags.ignore_permissions = True
		if doc.docstatus == 1:
			doc.cancel()
		else:
			doc.status = "Cancelled"
			doc.save(ignore_permissions=True)
		if not full_cancel:
			chunks = []
			if original_from < cancel_from:
				chunks.append((original_from, add_days(cancel_from, -1)))
			if original_to > cancel_to:
				chunks.append((add_days(cancel_to, 1), original_to))
			prev_name = doc.name
			for c_from, c_to in chunks:
				remainder = frappe.new_doc("Leave Application")
				remainder.flags.ignore_permissions = True
				remainder.flags.jew_cancel_split = True
				remainder.employee = original_employee
				remainder.employee_name = employee_doc.employee_name
				if remainder.meta.has_field("company"):
					remainder.company = employee_doc.get("company")
				remainder.leave_type = original_leave_type
				remainder.from_date = c_from
				remainder.to_date = c_to
				remainder.half_day = 0
				remainder.description = doc.get("description")
				remainder.status = "Open"
				if remainder.meta.has_field("jew_hrms_approval_status"):
					remainder.jew_hrms_approval_status = APPROVAL_STATUSES["approved"]
					_set_if_has(remainder, "current_approval_level", LEAVE_LEVELS["completed"])
				_set_if_has(remainder, "jew_cancel_split_from", doc.name)
				# Name it the way Frappe's own "Amend" does (original-1, then
				# original-2 for a second split chunk, chained off the first
				# remainder so the two don't collide on the same "-1") so it
				# stays visibly traceable back to the cancelled leave it came
				# from, instead of an unrelated next-in-sequence HR-LAP-... id.
				# Only the FIRST chunk can be an amendment (original-1): Frappe refuses to amend a document that is not cancelled,
				# so a second chunk (cancelled range in the middle) gets a normal new name and points back via jew_cancel_split_from.
				if remainder.meta.has_field("amended_from") and prev_name == doc.name:
					remainder.amended_from = prev_name
				# jew_cancel_split_from points at `doc`, which is ALREADY cancelled by
				# this point - Frappe's default link validation refuses to link to a
				# cancelled document, so this insert needs to skip that check.
				remainder.flags.ignore_links = True
				remainder.insert(ignore_permissions=True)
				prev_name = remainder.name
				remainder.reload()
				remainder.flags.ignore_permissions = True
				remainder.status = "Approved"
				if remainder.docstatus == 0:
					remainder.submit()
				remainder_names.append(remainder.name)
		frappe.db.set_value("Leave Application", doc.name, "jew_cancel_status", CANCEL_REQUEST_STATUSES["approved"])
		frappe.db.set_value("Leave Application", doc.name, "jew_cancel_decided_by", frappe.session.user)
		frappe.db.set_value("Leave Application", doc.name, "jew_cancel_decided_on", now_datetime())
		frappe.db.set_value("Leave Application", doc.name, "jew_cancel_remarks", remarks or "")
	return remainder_names


# ---- HOD cancels a leave of his own staff (pending or already approved; whole leave or some of its days). The employee gets
# an e-mail + app notification, HR a Desk bell. Approved leave goes through the same path as HR's cancellation approval
# (balance back, days outside the cancelled range re-filed as approved leave).
def _can_cancel_staff_leave(employee, user=None):
	u = user or frappe.session.user
	if _is_workflow_hr(u) or _is_workflow_md(u):
		return True
	own = _get_employee_for_user(u)
	if (own and own.name == employee) or not _is_any_dept_head(u):
		return False
	scope = _hod_scope(u)
	return employee in (scope if scope is not None else set(_attendance_team_names(u)))


@frappe.whitelist()
def get_team_leaves(days_back=31):
	"""Leaves (pending + approved) of the staff this user may cancel, from `days_back` days ago onwards."""
	_require_login()
	u = frappe.session.user
	full = _is_workflow_hr(u) or _is_workflow_md(u)
	if not (full or _is_any_dept_head(u)):
		return _fail("You do not have permission.", "permission_denied")
	filters = {"to_date": [">=", add_days(today(), -min(max(cint(days_back) or 31, 1), 120))], "docstatus": ["<", 2], "status": ["not in", ["Cancelled", "Rejected"]]}
	if not full:
		scope = _hod_scope(u)
		names = set(scope if scope is not None else _attendance_team_names(u))
		own = _get_employee_for_user(u)
		names.discard(own.name if own else None)
		filters["employee"] = ["in", sorted(n for n in names if n) or ["__none__"]]
	fields = ["name", "employee", "employee_name", "leave_type", "from_date", "to_date", "total_leave_days", "half_day", "half_day_date", "status", "docstatus", "description"]
	meta = frappe.get_meta("Leave Application")
	fields += [f for f in ("jew_hrms_approval_status", "custom_half_day_type", "jew_cancel_status") if meta.has_field(f)]
	rows = frappe.get_all("Leave Application", filters=filters, fields=fields, order_by="from_date desc", limit_page_length=500)
	rows = [r for r in rows if not str(r.get("jew_hrms_approval_status") or "").startswith(("Rejected", "Cancelled"))]
	emps = {e.name: e for e in frappe.get_all("Employee", filters={"name": ["in", sorted({r.employee for r in rows}) or ["__none__"]]}, fields=["name", "designation", "custom_project"])}
	projects = {p.name: p.project_name for p in frappe.get_all("Project", fields=["name", "project_name"])}
	docs = {}
	for r in rows:
		e = emps.get(r.employee) or frappe._dict()
		r.designation = e.designation or ""
		r.project = projects.get(e.custom_project, e.custom_project or "")
		r.approval_status = r.get("jew_hrms_approval_status") or r.status
		r.approved = r.docstatus == 1
		if r.docstatus == 0:
			docs.setdefault(r.employee, frappe.get_doc("Employee", r.employee))
			r.pending_with = _pending_with_text("Leave Application", r, docs[r.employee])
	return _ok({"leaves": rows, "count": len(rows)})


@frappe.whitelist(methods=["POST"])
def hod_cancel_leave(name=None, reason=None, from_date=None, to_date=None):
	"""Department Head (or HR / MD) cancels a leave of his staff - the whole leave, or (approved leave only) some of its days."""
	_require_login()
	reason = " ".join(str(reason or "").split())
	if not name or not frappe.db.exists("Leave Application", name):
		return _fail("Leave request not found.", "not_found")
	if len(reason) < 3:
		return _fail("Please write the reason for cancelling.", "reason_required")
	doc = frappe.get_doc("Leave Application", name)
	if not _can_cancel_staff_leave(doc.employee):
		return _fail("You can cancel leave only for your own staff.", "permission_denied")
	st = str(doc.get("jew_hrms_approval_status") or doc.status or "")
	if doc.docstatus == 2 or str(doc.status) in ("Cancelled", "Rejected") or st.startswith(("Rejected", "Cancelled")):
		return _fail("This leave is already cancelled or rejected.", "already_finalised")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	full_from, full_to = getdate(doc.from_date), getdate(doc.to_date)
	try:
		c_from = getdate(from_date) if from_date else full_from
		c_to = getdate(to_date) if to_date else full_to
	except Exception:
		return _fail("Invalid dates.", "validation_error")
	if c_from > c_to or c_from < full_from or c_to > full_to:
		return _fail("Cancel dates must be within the leave ({0} to {1}).".format(_fmt_dmy(full_from), _fmt_dmy(full_to)), "validation_error")
	partial = (c_from, c_to) != (full_from, full_to)
	if partial and (doc.docstatus != 1 or cint(doc.get("half_day"))):
		return _fail("Only an approved full-day leave can be cancelled for some of its days. Cancel the whole leave instead.", "validation_error")
	days = 0.5 if cint(doc.get("half_day")) and full_from == full_to else date_diff(c_to, c_from) + 1
	who = _user_display_name(frappe.session.user)
	role = "HR" if _is_workflow_hr() else ("MD" if _is_workflow_md() else "Department Head")
	note = "Cancelled by {0} ({1}): {2}".format(who, role, reason)
	remainder = []
	try:
		if doc.docstatus == 1:
			remainder = _execute_leave_cancellation(doc, employee_doc, c_from, c_to, note)
			for f, v in (("jew_cancel_from_date", c_from), ("jew_cancel_to_date", c_to), ("jew_cancel_days", days), ("jew_cancel_reason", reason),
			             ("jew_cancel_requested_on", now_datetime())):
				if frappe.get_meta("Leave Application").has_field(f):
					frappe.db.set_value("Leave Application", doc.name, f, v, update_modified=False)
		else:
			doc.flags.ignore_permissions = True
			doc.status = "Cancelled"
			_set_if_has(doc, "jew_hrms_approval_status", APPROVAL_STATUSES["cancelled"])
			_set_if_has(doc, "current_approval_level", LEAVE_LEVELS["cancelled"])
			doc.save(ignore_permissions=True)
		frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "Leave Application", "reference_name": doc.name,
		                "content": "{0} - {1} ({2:g} day(s))".format(frappe.utils.escape_html(note), _fmt_span(c_from, c_to), flt(days))}).insert(ignore_permissions=True)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(frappe.get_traceback(), "JEW HRMS hod_cancel_leave failed")
		return _fail("Unable to cancel this leave. Please try again or contact IT.", "setup_incomplete")
	mailed = _notify_staff_leave_cancelled(doc, employee_doc, c_from, c_to, days, reason, who, role, remainder)
	return _ok({"remainder_leaves": remainder, "mailed": bool(mailed)},
	           "Leave cancelled." + (" {0} has been informed by e-mail.".format(employee_doc.employee_name) if mailed else " The employee has no e-mail - informed in the app only."))


def _fmt_span(a, b):
	return _fmt_dmy(a) if getdate(a) == getdate(b) else "{0} to {1}".format(_fmt_dmy(a), _fmt_dmy(b))


def _notify_staff_leave_cancelled(doc, employee_doc, c_from, c_to, days, reason, who, role, remainder):
	"""E-mail + app notification to the employee, Desk bell to HR. Returns the e-mail address used ('' when none). Best-effort."""
	span = _fmt_span(c_from, c_to)
	name = employee_doc.employee_name or employee_doc.name
	rest = " The other days of this leave stay approved." if remainder else ""
	msg = "Your {0} for {1} ({2:g} day(s)) was cancelled by {3} ({4}). Reason: {5}.{6}".format(doc.leave_type, span, flt(days), who, role, reason, rest)
	_safe_insert_notification(doc.employee, "Leave cancelled by {0}".format(role), msg, "Warning", "Leave Application", doc.name)
	mail = ""
	try:
		mail = _applicant_email(employee_doc) or ""
		if mail:
			html = (
				'<div style="font-family:Arial,sans-serif;color:#101828;font-size:14px;">'
				"<p>Namaste {name},</p>"
				"<p>Your <b>{lt}</b> for <b>{span}</b> ({days:g} day(s)) has been <b style=\"color:#b42318\">cancelled</b> by <b>{who}</b> ({role}).</p>"
				"<p><b>Reason:</b> {reason}</p>{rest}"
				"<p>Please be present for duty on these day(s). If you have any question, talk to your Department Head or HR.</p>"
				"<p>Regards,<br>HR</p></div>"
			).format(name=frappe.utils.escape_html(name), lt=frappe.utils.escape_html(doc.leave_type), span=span, days=flt(days), who=frappe.utils.escape_html(who), role=role,
			         reason=frappe.utils.escape_html(reason), rest="<p>The other days of this leave stay approved.</p>" if remainder else "")
			frappe.sendmail(recipients=[mail], subject="Leave cancelled: {0} {1}".format(doc.leave_type, span), message=html,
			                sender=_hrms_sender_email(), reference_doctype="Leave Application", reference_name=doc.name)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS staff leave cancel mail failed")
		mail = ""
	try:
		me = str(frappe.db.get_value("User", frappe.session.user, "email") or frappe.session.user).lower()
		hr = [e for e in _hr_emails() if e.lower() != me]
		_desk_bell_notify(hr, doc, "{0}: {1} {2} cancelled by {3} ({4}). Reason: {5}".format(name, doc.leave_type, span, who, role, reason[:150]))
	except Exception:
		pass
	return mail


@frappe.whitelist()
def request_late_early_cancellation(name=None, reason=None):
	"""Employee-initiated cancellation REQUEST for an already-Approved Late
	Coming / Early Going application - single-day record, so this is always an
	all-or-nothing request (no partial-day concept like Leave has)."""
	employee = _get_current_employee()
	if not name or not frappe.db.exists("JEW Late Early Application", name):
		return _fail("Application not found.", "not_found")
	doc = frappe.get_doc("JEW Late Early Application", name)
	if doc.employee != employee.name and not _is_admin():
		return _fail("You do not have permission.", "permission_denied")
	if doc.status != "Approved":
		return _fail("Only an approved application can have a cancellation requested.", "invalid_status")
	if doc.get("jew_cancel_status") == CANCEL_REQUEST_STATUSES["pending_hr"]:
		return _fail("A cancellation request is already pending for this application.", "already_pending")
	if not reason:
		return _fail("Reason is required.", "validation_error")
	doc.jew_cancel_status = CANCEL_REQUEST_STATUSES["pending_hr"]
	doc.jew_cancel_reason = reason
	doc.jew_cancel_requested_on = now_datetime()
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	_notify_hr_of_cancellation_request(doc, employee, doc.application_type, doc.application_date, doc.application_date, 1, reason)
	return _ok({"name": doc.name, "whatsapp": _safe_request_whatsapp("late_early_cancel_request", doc)}, "Cancellation request sent to HR.")


@frappe.whitelist()
def decide_late_early_cancellation(name=None, action=None, remarks=None):
	"""HR-only decision on a pending Late/Early cancellation request."""
	if not _is_workflow_hr():
		# STRICT - the requirement is explicitly "only HR may cancel", not any admin
		# role, so this deliberately does not fall back to _is_admin() the way most
		# other permission checks in this file do.
		return _fail("You do not have permission.", "permission_denied")
	if not name or not frappe.db.exists("JEW Late Early Application", name):
		return _fail("Application not found.", "not_found")
	if action not in ("approve", "reject"):
		return _fail("A valid action is required.", "validation_error")
	doc = frappe.get_doc("JEW Late Early Application", name)
	if doc.get("jew_cancel_status") != CANCEL_REQUEST_STATUSES["pending_hr"]:
		return _fail("No pending cancellation request on this application.", "invalid_status")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	reason = doc.jew_cancel_reason
	if action == "reject":
		if not remarks:
			return _fail("Remarks are required to reject.", "validation_error")
		doc.jew_cancel_status = CANCEL_REQUEST_STATUSES["rejected"]
		doc.jew_cancel_decided_by = frappe.session.user
		doc.jew_cancel_decided_on = now_datetime()
		doc.jew_cancel_remarks = remarks
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		_notify_cancellation_decision(doc, employee_doc, doc.application_type, "Rejected", remarks, doc.application_date, doc.application_date, 1, reason)
		return _ok(message="Cancellation request rejected.")
	doc.status = "Cancelled"
	doc.jew_cancel_status = CANCEL_REQUEST_STATUSES["approved"]
	doc.jew_cancel_decided_by = frappe.session.user
	doc.jew_cancel_decided_on = now_datetime()
	doc.jew_cancel_remarks = remarks or ""
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	_notify_cancellation_decision(doc, employee_doc, doc.application_type, "Approved", remarks, doc.application_date, doc.application_date, 1, reason)
	return _ok(message="Cancellation approved.")


@frappe.whitelist()
def apply_leave(employee=None, leave_type=None, from_date=None, to_date=None, half_day=0, half_day_date=None, half_day_type=None, reason=None, attachment=None):
	# This whole pre-check block runs BEFORE the try/except further down, so any
	# PermissionError raised in here (e.g. by _get_current_employee() if the
	# session/employee lookup misbehaves for some real request) used to propagate
	# fully unhandled: Frappe treats PermissionError as an "expected" exception
	# and does NOT write it to Error Log by default, so this was a completely
	# silent failure mode - the user saw a generic "You do not have permission"
	# with literally no trace of it anywhere. Wrapping it here is what finally
	# makes the next real occurrence diagnosable.
	try:
		is_admin = _is_admin() and (not employee or _in_hod_scope(employee))   # HOD with Admin role: only for his own staff
		current_employee = None if employee and is_admin else _get_current_employee()
	except frappe.PermissionError:
		frappe.log_error(
			"apply_leave pre-check PermissionError: employee={0}, user={1}\n{2}".format(
				employee, frappe.session.user, traceback.format_exc()),
			"JEW HRMS apply_leave PermissionError (pre-checks)",
		)
		return _fail("You do not have permission.", "permission_denied")
	if employee and current_employee and employee != current_employee.name and not is_admin:
		# Same diagnostic gap as the PermissionError branch below: this generic
		# message has hit real users on the live app with no way to tell WHICH of
		# the two return points in this function actually fired. Log the values
		# so the next occurrence is finally traceable.
		frappe.log_error(
			"apply_leave permission_denied (early check): called_employee={0}, current_employee={1}, is_admin={2}, user={3}".format(
				employee, current_employee.name, is_admin, frappe.session.user),
			"JEW HRMS apply_leave permission_denied (early check)",
		)
		return _fail("You do not have permission.", "permission_denied")
	try:
		if employee and is_admin:
			employee_doc = frappe.get_doc("Employee", employee)
		elif current_employee:
			employee_doc = current_employee
		else:
			return _fail("Employee is required.", "validation_error")
	except frappe.PermissionError:
		frappe.log_error(
			"apply_leave employee_doc PermissionError: employee={0}, user={1}\n{2}".format(
				employee, frappe.session.user, traceback.format_exc()),
			"JEW HRMS apply_leave PermissionError (employee lookup)",
		)
		return _fail("You do not have permission.", "permission_denied")
	if not all([leave_type, from_date, to_date]):
		return _fail("Leave type, from date and to date are required.", "validation_error")
	if not str(reason or "").strip():
		return _fail("Please write the reason for the leave.", "reason_required")   # the approver must see why
	if employee_doc.get("status") and employee_doc.status != "Active":
		return _fail("Employee is inactive. Please contact HR.", "permission_denied")
	if not frappe.db.exists("Leave Type", leave_type):
		return _fail("Leave type is not configured. Please contact HR/Admin.", "leave_type_not_configured")
	try:
		from_dt = getdate(from_date)
		to_dt = getdate(to_date)
		half_dt = getdate(half_day_date) if half_day_date else None
	except Exception:
		return _fail("Invalid leave dates.", "validation_error")
	if from_dt > to_dt:
		return _fail("From date cannot be after To date.", "validation_error")
	backdate_days = cint(_hr_rule("leave.backdate", LEAVE_BACKDATE_ALLOWED_DAYS, employee_doc.name))
	if not is_admin and from_dt < add_days(getdate(today()), -backdate_days):
		return _fail(
			"Leave cannot be back-dated more than {0} days. Please contact HR.".format(backdate_days),
			"past_date_not_allowed",
		)
	is_half_day = _bool(half_day)
	if is_half_day and not half_dt:
		return _fail("Half Day Date is required.", "validation_error")
	if half_dt and (half_dt < from_dt or half_dt > to_dt):
		return _fail("Half Day Date must be between From Date and To Date.", "validation_error")
	if is_half_day and from_dt != to_dt:
		return _fail("Half day can only be applied on a single-day leave (From and To must be the same day).", "half_day_multi_day")
	if _leave_overlap_exists(employee_doc.name, from_dt, to_dt):
		return _fail("Leave dates overlap with an existing leave.", "leave_overlap")
	if not _has_leave_allocation(employee_doc.name, leave_type, from_dt, to_dt):
		return _fail("Leave allocation not found. Please contact HR.", "leave_allocation_not_found")
	cl_cap_error = _check_casual_monthly_cap(employee_doc.name, leave_type, from_dt, to_dt, is_half_day)
	if cl_cap_error:
		return cl_cap_error
	_rule_block = _rules_fire("Leave applied", employee_doc.name, lambda: _re().request_context(
		employee_doc.name, "leave", from_dt, to_dt, is_half_day, leave_type))
	if _rule_block:
		return _fail(_rule_block, "blocked_by_rule")
	try:
		doc = frappe.new_doc("Leave Application")
		doc.employee = employee_doc.name
		doc.employee_name = employee_doc.employee_name
		if doc.meta.has_field("company"):
			doc.company = employee_doc.get("company")
		doc.leave_type = leave_type
		doc.from_date = from_dt
		doc.to_date = to_dt
		doc.half_day = int(is_half_day)
		if is_half_day:
			_set_if_has(doc, "half_day_date", half_dt)
			_set_if_has(doc, "total_leave_days", 0.5)
			_set_if_has(doc, "custom_half_day_type", half_day_type or "First Half")
		doc.description = reason
		doc.status = "Open"
		if attachment and doc.meta.has_field("attachment"):
			# Set BEFORE insert, not after: the after_insert hook
			# (send_initial_leave_stage_email) fires the very first approver email
			# during doc.insert() below, and it needs doc.attachment already
			# populated to attach the file to that email.
			doc.attachment = attachment
		if doc.meta.has_field("jew_hrms_approval_status"):
			init_status, init_level = _initial_leave_stage(employee_doc, from_dt)
			doc.jew_hrms_approval_status = init_status
			_set_if_has(doc, "current_approval_level", init_level)
			if init_status == APPROVAL_STATUSES["pending_md"]:
				_set_if_has(doc, "owner_stage_started_on", now_datetime())
		doc.insert(ignore_permissions=True)
		if doc.get("attachment"):
			_link_attachment_to_leave(doc)
		_safe_insert_notification(employee_doc.name, "Leave submitted", f"{leave_type} leave is pending approval.", "Info", "Leave Application", doc.name)
		# Approver email is sent by the after_insert hook (send_initial_leave_stage_email)
		# during doc.insert() above — no explicit call here (avoids a duplicate email).
		message = "Leave request submitted successfully."
		frappe.db.commit()
		# WhatsApp text for the group post. Built AFTER the commit and fully isolated: whatever happens here the
		# leave stays submitted and the response stays a success (an error would hit the generic handler below).
		whatsapp = None
		try:
			whatsapp = _leave_whatsapp_payload(doc, employee_doc)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS leave WhatsApp text failed")
		return _ok({"name": doc.name, "leave_application": doc.name, "docstatus": doc.docstatus, "approval_status": _leave_approval_status(doc), "whatsapp": whatsapp}, message)
	except frappe.PermissionError:
		frappe.db.rollback()
		# This has hit multiple real employees on the live app while an identical
		# console replay always succeeds - meaning something in this insert/hook
		# chain occasionally raises a genuine PermissionError only under real
		# request conditions. Log the full traceback so the NEXT occurrence is
		# finally diagnosable instead of silently returning this generic message.
		frappe.log_error(traceback.format_exc(), "JEW HRMS apply_leave PermissionError")
		return _fail("You do not have permission.", "permission_denied")
	except frappe.ValidationError as exc:
		# HRMS raises clean, user-facing messages here (insufficient balance,
		# holiday/overlap conflicts, etc.). Surface them instead of the generic
		# fallback so employees know exactly why the leave was rejected.
		frappe.db.rollback()
		clean = frappe.utils.strip_html(str(exc) or "").strip()
		low = clean.lower()
		if "allocation" in low:
			return _fail("Leave allocation not found. Please contact HR.", "leave_allocation_not_found")
		if "balance" in low or "not enough" in low:
			return _fail(clean or "Insufficient leave balance for this leave type.", "insufficient_balance")
		return _fail(clean or "Unable to submit leave. Please contact HR.", "validation_error")
	except Exception as exc:
		frappe.db.rollback()
		text = str(exc)
		if "Leave Allocation" in text or "allocation" in text.lower():
			return _fail("Leave allocation not found. Please contact HR.", "leave_allocation_not_found")
		if "Leave Type" in text:
			return _fail("Leave type is not configured.", "leave_type_not_configured")
		if "Employee" in text and "not" in text.lower():
			return _fail("Employee not linked. Please contact HR.", "employee_not_linked")
		frappe.log_error(traceback.format_exc(), "JEW HRMS apply_leave failed")
		return _fail("Unable to submit leave. Please contact HR.", "setup_incomplete")


def _whatsapp_group_url(employee=None):
	"""Group the app opens for "Send to WhatsApp group": the group set on the employee's Project
	(Project.custom_whatsapp_group_url, e.g. 6J Chhatarpur has its own) when there is one, else the company group
	(site config "jew_hrms_leave_whatsapp_group_url" / LEAVE_WHATSAPP_GROUP_URL). "" in site config switches the step off
	for everyone."""
	default = frappe.conf.get("jew_hrms_leave_whatsapp_group_url", LEAVE_WHATSAPP_GROUP_URL)
	if not default or not employee:
		return default
	try:
		project = frappe.db.get_value("Employee", employee, "custom_project")
		url = frappe.db.get_value("Project", project, "custom_whatsapp_group_url") if project else None
		return (url or "").strip() or default
	except Exception:
		return default


def _leave_whatsapp_payload(doc, employee_doc=None):
	"""{"text", "group_url"} for posting a leave request in the WhatsApp group, or None when the step is switched off.
	The text is plain WhatsApp markup (*bold*, new lines). No approval status on purpose - it is posted right after
	applying, when it is always "pending"."""
	group_url = _whatsapp_group_url(doc.get("employee") or (employee_doc.name if employee_doc else None))
	if not group_url:
		return None
	emp = employee_doc or frappe.get_doc("Employee", doc.employee)

	def _d(value):
		return getdate(value).strftime("%d/%m/%Y")

	from_dt, to_dt = getdate(doc.from_date), getdate(doc.to_date)
	if doc.get("half_day"):
		half = str(doc.get("custom_half_day_type") or "").strip()
		span = "%s (Half day%s)" % (_d(from_dt), " - " + half if half else "")
	else:
		days = flt(doc.get("total_leave_days") or 0) or (date_diff(to_dt, from_dt) + 1)
		count = "%g day%s" % (days, "" if days == 1 else "s")
		span = "%s (%s)" % (_d(from_dt), count) if from_dt == to_dt else "%s to %s (%s)" % (_d(from_dt), _d(to_dt), count)
	dept = str(emp.get("department") or "").strip()
	if " - " in dept:                       # drop the company suffix of the department ("Accounts - AIL")
		head, tail = dept.rsplit(" - ", 1)
		if len(tail) <= 8:
			dept = head
	reason = " ".join(frappe.utils.strip_html(str(doc.get("description") or "")).split())
	if len(reason) > 300:
		reason = reason[:297].rstrip() + "..."
	lines = ["*Leave Application*", "Employee: %s (%s)" % (emp.get("employee_name") or emp.name, emp.name)]
	if dept:
		lines.append("Department: %s" % dept)
	lines += [
		"Leave type: %s" % doc.leave_type,
		"Dates: %s" % span,
		"Reason: %s" % (reason or "-"),
		"Applied on: %s" % get_datetime(doc.creation).strftime("%d/%m/%Y, %I:%M %p"),
	]
	return {"text": "\n".join(lines), "group_url": group_url}


@frappe.whitelist()
def get_leave_whatsapp(name=None):
	"""The WhatsApp text for an existing leave request - lets the app offer "Send to WhatsApp group" again later."""
	try:
		me = _get_current_employee().name
	except frappe.PermissionError:
		me = None
	if not name or not frappe.db.exists("Leave Application", name):
		return _fail("This leave request no longer exists.", "not_found")
	doc = frappe.get_doc("Leave Application", name)
	if doc.employee != me and not _is_admin():
		return _fail("You do not have permission.", "permission_denied")
	payload = _leave_whatsapp_payload(doc)
	if not payload:
		return _fail("WhatsApp sharing is switched off.", "disabled")
	return _ok({"whatsapp": payload})


_WA_REQUEST_DOCTYPES = {"late_early": "JEW Late Early Application", "on_duty": "Attendance Request", "regularization": "JEW Attendance Regularization",
						"leave_cancelled": "Leave Application", "leave_cancel_request": "Leave Application",
						"late_early_cancelled": "JEW Late Early Application", "late_early_cancel_request": "JEW Late Early Application"}


def _wa_time(value):
	try:
		return frappe.utils.get_time(str(value)).strftime("%I:%M %p").lstrip("0")
	except Exception:
		return str(value or "")


def _wa_clean(text, limit=300):
	text = " ".join(frappe.utils.strip_html(str(text or "")).split())
	return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _request_whatsapp_payload(kind, doc, employee_doc=None):
	"""{"text", "group_url"} for posting an On Duty / Late-Early / Regularization request in the same WhatsApp group
	as leave requests (see _leave_whatsapp_payload). Same format rules: WhatsApp *bold* title, no approval status."""
	group_url = _whatsapp_group_url(doc.get("employee") or (employee_doc.name if employee_doc else None))
	if not group_url:
		return None
	emp = employee_doc or frappe.get_doc("Employee", doc.employee)

	def _d(value):
		return getdate(value).strftime("%d/%m/%Y")

	def _span(from_dt, to_dt, days=None, half=False, half_type=""):
		from_dt, to_dt = getdate(from_dt), getdate(to_dt)
		if half:
			return "%s (Half day%s)" % (_d(from_dt), " - " + half_type if half_type else "")
		days = flt(days or 0) or (date_diff(to_dt, from_dt) + 1)
		count = "%g day%s" % (days, "" if days == 1 else "s")
		return "%s (%s)" % (_d(from_dt), count) if from_dt == to_dt else "%s to %s (%s)" % (_d(from_dt), _d(to_dt), count)

	footer_label, footer_dt = "Applied on", doc.creation
	if kind == "late_early":
		title = "*%s Request*" % (doc.get("application_type") or "Late / Early")
		rows = [("Date", _d(doc.application_date)), ("Expected time", _wa_time(doc.expected_time)), ("Reason", _wa_clean(doc.reason))]
	elif kind == "on_duty":
		title = "*On Duty Request*"
		from_dt, to_dt = getdate(doc.from_date), getdate(doc.to_date)
		days = date_diff(to_dt, from_dt) + 1
		span = _d(from_dt) if from_dt == to_dt else "%s to %s" % (_d(from_dt), _d(to_dt))
		if doc.get("half_day") and doc.get("half_day_date"):
			part = str(doc.get("custom_half_day_type") or "").strip()
			span += (" (Half day on %s" % _d(doc.half_day_date) if from_dt != to_dt else " (Half day") + (" · %s On Duty)" % part if part else ")")
		else:
			span += " (%d day%s)" % (days, "" if days == 1 else "s")
		reason, time_text = str(doc.get("explanation") or ""), ""
		reason = __import__("re").sub(r"^\[[^\]]*On Duty[^\]]*\]\s*", "", reason)
		m = __import__("re").search(r"\(Time:\s*(.+?)\)\s*$", reason)          # request_on_duty folds the time window into the text
		if m:
			time_text, reason = m.group(1).strip(), reason[: m.start()]
		rows = [("Dates", span)] + ([("Time", time_text)] if time_text else []) + [("Reason", _wa_clean(reason))]
	elif kind == "regularization":
		title = "*Attendance Regularization*"
		rows = [("Date", _d(doc.attendance_date)), ("Issue", doc.get("issue_type")), ("Reason", _wa_clean(doc.get("remarks")))]
	elif kind in ("leave_cancelled", "leave_cancel_request"):
		half = bool(doc.get("half_day"))
		half_type = str(doc.get("custom_half_day_type") or "").strip()
		leave_span = _span(doc.from_date, doc.to_date, doc.get("total_leave_days"), half, half_type)
		if kind == "leave_cancelled":
			title = "*Leave Cancelled*"
			rows = [("Leave type", doc.leave_type), ("Dates", leave_span)]
			footer_label, footer_dt = "Cancelled on", doc.modified
		else:
			title = "*Leave Cancellation Request*"
			c_from, c_to = doc.get("jew_cancel_from_date") or doc.from_date, doc.get("jew_cancel_to_date") or doc.to_date
			rows = [("Leave type", doc.leave_type), ("Leave dates", leave_span), ("Cancel dates", _span(c_from, c_to, doc.get("jew_cancel_days"), half, half_type)),
					("Reason", _wa_clean(doc.get("jew_cancel_reason")))]
			footer_label, footer_dt = "Requested on", doc.get("jew_cancel_requested_on") or doc.modified
	elif kind in ("late_early_cancelled", "late_early_cancel_request"):
		kind_name = doc.get("application_type") or "Late / Early"
		base = [("Date", _d(doc.application_date)), ("Expected time", _wa_time(doc.expected_time))]
		if kind == "late_early_cancelled":
			title = "*%s Cancelled*" % kind_name
			rows = base
			footer_label, footer_dt = "Cancelled on", doc.modified
		else:
			title = "*%s Cancellation Request*" % kind_name
			rows = base + [("Reason", _wa_clean(doc.get("jew_cancel_reason")))]
			footer_label, footer_dt = "Requested on", doc.get("jew_cancel_requested_on") or doc.modified
	else:
		return None
	dept = str(emp.get("department") or "").strip()
	if " - " in dept:                       # drop the company suffix of the department ("Accounts - AIL")
		head, tail = dept.rsplit(" - ", 1)
		if len(tail) <= 8:
			dept = head
	lines = [title, "Employee: %s (%s)" % (emp.get("employee_name") or emp.name, emp.name)]
	if dept:
		lines.append("Department: %s" % dept)
	lines += ["%s: %s" % (label, value or "-") for label, value in rows]
	lines.append("%s: %s" % (footer_label, get_datetime(footer_dt).strftime("%d/%m/%Y, %I:%M %p")))
	return {"text": "\n".join(lines), "group_url": group_url}


def _safe_request_whatsapp(kind, doc, employee_doc=None):
	"""Never raises - a WhatsApp text problem must not turn a saved request into an error."""
	try:
		return _request_whatsapp_payload(kind, doc, employee_doc)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS request WhatsApp text failed")
		return None


@frappe.whitelist()
def get_request_whatsapp(kind=None, name=None):
	"""WhatsApp text for an existing On Duty / Late-Early / Regularization request (owner or admin)."""
	doctype = _WA_REQUEST_DOCTYPES.get(kind)
	if not doctype:
		return _fail("Unknown request type.", "validation_error")
	try:
		me = _get_current_employee().name
	except frappe.PermissionError:
		me = None
	if not name or not frappe.db.exists(doctype, name):
		return _fail("This request no longer exists.", "not_found")
	doc = frappe.get_doc(doctype, name)
	if doc.employee != me and not _is_admin():
		return _fail("You do not have permission.", "permission_denied")
	payload = _request_whatsapp_payload(kind, doc)
	if not payload:
		return _fail("WhatsApp sharing is switched off.", "disabled")
	return _ok({"whatsapp": payload})


@frappe.whitelist()
def get_my_leaves(limit=50):
	employee = _get_current_employee()
	fields = ["name", "leave_type", "from_date", "to_date", "status", "description", "half_day", "half_day_date", "docstatus"]
	if _approval_field_exists():
		fields.extend(["jew_hrms_approval_status", "reject_reason", "dept_head_approved_by", "owner_approved_by"])
	if frappe.get_meta("Leave Application").has_field("attachment"):
		fields.append("attachment")
	if frappe.get_meta("Leave Application").has_field("custom_half_day_type"):
		fields.append("custom_half_day_type")
	if frappe.get_meta("Leave Application").has_field("jew_cancel_status"):
		fields.extend(["jew_cancel_status", "jew_cancel_from_date", "jew_cancel_to_date", "jew_cancel_days", "jew_cancel_remarks"])
	leaves = frappe.get_list("Leave Application", filters={"employee": employee.name}, fields=fields, order_by="from_date desc", limit_page_length=int(limit or 50), ignore_permissions=True)
	for leave in leaves:
		leave.approval_status = leave.get("jew_hrms_approval_status") or leave.status
		leave.editable = _leave_is_pre_approval(leave)
		leave.employee = employee.name
		leave.pending_with = _pending_with_text("Leave Application", leave, employee)
	return _ok({"leaves": leaves})


@frappe.whitelist()
def cancel_leave(name=None):
	employee = _get_current_employee()
	if not name or not frappe.db.exists("Leave Application", name):
		# Confirmed root cause of a confusing "Cancel failed" for real users: the
		# app's "My requests" list is only fetched when the Leave tab opens, so if
		# the record is deleted elsewhere (e.g. via Desk) while that list is still
		# on screen, tapping its stale Cancel button used to crash here with a raw
		# DoesNotExistError instead of a clear message.
		return _fail("This leave request no longer exists. Pull to refresh and try again.", "not_found")
	doc = frappe.get_doc("Leave Application", name)
	if doc.employee != employee.name and not (_is_admin() and _in_hod_scope(doc.employee)):
		frappe.throw(_("Permission denied"), frappe.PermissionError)
	# The explicit self/admin check above is the real gate - same as every other
	# whitelisted function in this file, skip the framework's own has_permission
	# check (which for this doctype means our custom leave_application_has_permission
	# hook) so a mismatch there can never surface as a confusing "Cancel failed"
	# for an employee cancelling their own leave.
	doc.flags.ignore_permissions = True
	if doc.docstatus == 1:
		doc.cancel()
	else:
		doc.status = "Cancelled"
		_set_if_has(doc, "jew_hrms_approval_status", APPROVAL_STATUSES["cancelled"])
		doc.save(ignore_permissions=True)
	frappe.db.commit()
	return _ok({"whatsapp": _safe_request_whatsapp("leave_cancelled", doc)}, "Leave cancelled")


@frappe.whitelist()
def get_pending_leaves():
	"""Pending leaves the CURRENT user may actually act on (strict — see
	_leave_stage_actor): a dept head sees only their own employees' dept-head-stage
	leaves; MD (Aditya) sees MD-stage; HR (Kavita) sees HR-stage."""
	_require_login()
	user = frappe.session.user
	fields = ["name", "employee", "employee_name", "leave_type", "from_date", "to_date",
	          "description", "status", "half_day", "jew_hrms_approval_status", "current_approval_level", "reject_reason", "creation", "total_leave_days", "posting_date"]
	pending = [APPROVAL_STATUSES["pending_dept_head"], APPROVAL_STATUSES["pending_md"],
	           APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]]
	if _day_decision_ready("Leave Application"):
		fields.append("jew_day_decision_dh")
	rows = frappe.get_all("Leave Application", filters={"jew_hrms_approval_status": ["in", pending], "docstatus": 0},
	                      fields=fields, order_by="from_date asc", limit_page_length=0, ignore_permissions=True)
	result = []
	for r in rows:
		emp = frappe.get_doc("Employee", r.employee) if r.get("employee") else None
		actor = _leave_stage_actor(r.get("jew_hrms_approval_status"), user, emp, name=r.name)
		if actor:
			r["approval_status"] = r.get("jew_hrms_approval_status") or r.status
			# 10 Dec 2026: Present / Half Day / Absent / Late Coming / Early Going buttons (decide_request_day)
			r["day_options"] = _day_options_leave(actor, r.employee, r.name)
			r["dh_day_decision"] = r.get("jew_day_decision_dh")
			# Same "leave taken in last 15 days" figure shown in the approval emails and
			# on the Desk form - shown in the app too when this pending-leaves screen opens.
			r["recent_leave_count"] = _recent_leave_days_count(r.employee, r.get("creation"), exclude_name=r.name)
			r["recent_leave_after_count"] = _recent_leave_days_count(r.employee, r.get("creation"), exclude_name=r.name, after=True)
			r.update(_approval_context(r.employee, None))
			try:
				from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on
				r["ctx_leave_balance"] = get_leave_balance_on(r.employee, r.leave_type, r.from_date)
			except Exception:
				pass
			result.append(r)
	return _ok({"leaves": result})


def _is_workflow_md(user=None):
	"""MD approver = holds the JEW HRMS Owner role ONLY (tight — not the broad
	OWNER_ROLES which also matches System Manager). Trimmed to a single MD."""
	return "JEW HRMS Owner" in _roles(user)


def _is_workflow_hr(user=None):
	"""HR approver = holds the JEW HRMS HR role ONLY (tight — not the broad HR_ROLES
	which also matches HR Manager / HR User / Leave Approver)."""
	return "JEW HRMS HR" in _roles(user)


def _is_any_dept_head(user=None):
	"""True if this user is the configured department head (custom_dept_head_email) of
	any active employee — used to grant leave-approval access in the app to dept heads
	who hold no JEW HRMS approver role."""
	u = user or frappe.session.user
	if not u or u in ("Guest",):
		return False
	email = frappe.db.get_value("User", u, "email") or u
	return bool(
		frappe.db.exists("Employee", {"status": "Active", "custom_dept_head_email": email})
		or (email != u and frappe.db.exists("Employee", {"status": "Active", "custom_dept_head_email": u}))
	)


def _can_view_all_leaves(user=None):
	"""Full company-wide Leave Application visibility: Admin/System Manager, any HR
	role, or MD (JEW HRMS Owner). Department Heads are handled separately (team-only,
	not company-wide) by leave_application_permission_query / _has_permission below."""
	if _hod_scope(user) is not None:
		return False   # HOD with the Admin role: his own staff only (see _own_and_team_employees)
	return _is_admin(user) or _is_hr(user) or _is_workflow_md(user)


def _own_and_team_employees(user=None):
	"""This user's own Employee name plus their department-head team, as a set.
	Shared building block for every 'self + my team, unless Admin/HR/MD' permission
	check across Leave Application / Leave Details."""
	employee = _get_employee_for_user(user)
	names = set(_dept_head_team(user))
	if employee:
		names.add(employee.name)
	scope = _hod_scope(user)
	if scope is not None and _is_admin(user):
		names |= scope   # HOD with the Admin role: all of his own staff (team tree + his projects)
	return names


def _employee_scoped_permission_query(doctype, user=None):
	"""Generic Desk/report-view row filter, keyed off a doctype's `employee` link
	field: a plain employee sees only their own rows; a Department Head additionally
	sees their own team's; Admin/HR/MD see everyone (no filter)."""
	user = user or frappe.session.user
	if _can_view_all_leaves(user):
		return ""
	names = _own_and_team_employees(user)
	if not names:
		# No Employee record and not a dept head for anyone — see nothing.
		return "1=0"
	quoted = ", ".join(frappe.db.escape(n) for n in names)
	return f"`tab{doctype}`.employee in ({quoted})"


def _employee_scoped_has_permission(doc, user=None):
	"""Generic single-document counterpart of _employee_scoped_permission_query —
	guards direct-link/API access to one record (the list filter alone doesn't stop
	someone opening another employee's record by name/URL)."""
	user = user or frappe.session.user
	if _can_view_all_leaves(user):
		return True
	return doc.employee in _own_and_team_employees(user)


def leave_application_permission_query(user=None):
	"""Desk/report-view row filter for Leave Application: a plain employee sees only
	their own leave records; a Department Head additionally sees their own team's;
	Admin/HR/MD see everyone (no filter). Registered as `permission_query_conditions`
	in hooks.py — this is what actually stops one employee from browsing another's
	leave applications in Desk list/report views (previously unrestricted)."""
	return _employee_scoped_permission_query("Leave Application", user)


def leave_application_has_permission(doc, user=None, permission_type=None):
	"""Single-document counterpart of leave_application_permission_query — guards
	direct-link/API access to one Leave Application (the list filter alone doesn't
	stop someone opening another employee's record by name/URL)."""
	return _employee_scoped_has_permission(doc, user)


def leave_details_permission_query(user=None):
	"""Same self/team/everyone visibility rule as Leave Application, applied to the
	Leave Details admin doctype (monthly CL/PL/LWP booking). Leave Details' own
	create/submit/cancel stay gated to Admin/HR/MD by _require_roles() in
	leave_details.py regardless of this — this hook only governs who can *see* a
	record (the Employee DocPerm row added for read/report access)."""
	return _employee_scoped_permission_query("Leave Details", user)


def leave_details_has_permission(doc, user=None, permission_type=None):
	"""Single-document counterpart of leave_details_permission_query."""
	return _employee_scoped_has_permission(doc, user)


def _leave_stage_actor(status, user, employee_doc, name=None):
	"""Return (level_label, is_final) if `user` may act on `status`, else None. STRICT:
	dept-head stage → only that employee's configured dept head; MD stage → only the
	JEW HRMS Owner (Aditya); HR stage → only the JEW HRMS HR (Kavita). A super-admin can
	still edit the doc directly in Desk if a stage is ever stuck."""
	if employee_doc and _sole_approver(employee_doc.name, name):
		# sole approver decides at ANY pending stage and his decision is final (nobody else - MD / HR - acts on these)
		if status in (APPROVAL_STATUSES["pending_dept_head"], APPROVAL_STATUSES["pending_md"], APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]) and _is_sole_approver_user(employee_doc.name, user, name):
			return "HR", True
		return None
	if status == APPROVAL_STATUSES["pending_dept_head"] and employee_doc and _is_dept_head_of(user, employee_doc):
		return "Department Head", False
	if status == APPROVAL_STATUSES["pending_md"] and _is_workflow_md(user):
		return "MD", False
	if status in (APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]) and _is_workflow_hr(user):
		return "HR", True
	return None


@frappe.whitelist()
def get_recent_leave_info(name=None):
	"""Desk-side counterpart of the 'recent_leave_count' shown in the Dept
	Head/MD/HR approval-request emails - so an approver deciding straight from
	Desk (not the email) sees the same number: how many days of APPROVED leave
	this employee already took in the 15 days before the day this application
	was ACTUALLY APPLIED (doc.creation) - not before the leave's own from_date,
	which may be weeks in the future. Never throws for a non-approver; the
	Client Script just won't show the line if this comes back empty."""
	if not name or not frappe.db.exists("Leave Application", name):
		return {"recent_leave_count": None}
	doc = frappe.get_doc("Leave Application", name)
	if not doc.get("employee") or not doc.get("creation"):
		return {"recent_leave_count": None}
	count = _recent_leave_days_count(doc.employee, doc.creation, exclude_name=doc.name)
	return {
		"recent_leave_count": count,
		"after_count": _recent_leave_days_count(doc.employee, doc.creation, exclude_name=doc.name, after=True),
		"window_days": 15,
		"before_date": _fmt_dmy(doc.creation),
	}


@frappe.whitelist()
def can_i_approve_this_leave(name=None):
	"""Desk 'Leave Application Stage Approval Buttons' client script uses this to show
	Approve/Reject buttons. Returns {can_approve, stage}. NEVER throws for a
	non-approver (that would surface as a Desk error popup)."""
	try:
		if not name or not frappe.db.exists("Leave Application", name):
			return {"can_approve": False}
		doc = frappe.get_doc("Leave Application", name)
		if doc.docstatus != 0:
			return {"can_approve": False}
		status = _leave_approval_status(doc)
		employee_doc = frappe.get_doc("Employee", doc.employee) if doc.get("employee") else None
		actor = _leave_stage_actor(status, frappe.session.user, employee_doc, name=doc.name)
		return {"can_approve": bool(actor), "stage": status}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS can_i_approve_this_leave failed")
		return {"can_approve": False}


@frappe.whitelist()
def approve_leave(name=None, remarks=None):
	"""Advance a leave one stage: Dept Head → MD → HR (final) → Approved. The acting
	user must be authorised for the CURRENT stage. Emails the applicant (who approved)
	and the next approver only."""
	_require_login()
	doc = frappe.get_doc("Leave Application", name)
	status = _leave_approval_status(doc)
	if doc.docstatus == 2 or status in (APPROVAL_STATUSES["approved"], APPROVAL_STATUSES["cancelled"]) or str(doc.status) in ("Approved", "Cancelled", "Rejected"):
		return _fail("This leave is already finalised.", "already_finalised")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	user = frappe.session.user
	actor = _leave_stage_actor(status, user, employee_doc, name=doc.name)
	if not actor:
		return _fail("You cannot approve this leave at its current stage.", "permission_denied")
	level_label, is_final = actor
	approver_name = _user_display_name(user)
	if level_label == "Department Head":
		_set_if_has(doc, "dept_head_approved_by", user)
		_set_if_has(doc, "dept_head_approved_on", now_datetime())
		if remarks:
			_set_if_has(doc, "dept_head_approval_remarks", remarks)
		# Same-day / backdated leaves skip MD (Dept Head -> HR). So does a leave approved by a Department
		# Head who is ALSO an MD (_approver_is_md_like): one approval, then straight to HR.
		if _leave_skips_md(doc) or _approver_is_md_like(user):
			next_status, next_level, next_label = APPROVAL_STATUSES["pending_hr"], LEAVE_LEVELS["hr"], "HR"
		else:
			next_status, next_level, next_label = APPROVAL_STATUSES["pending_md"], LEAVE_LEVELS["md"], "MD"
		doc.jew_hrms_approval_status = next_status
		_set_if_has(doc, "current_approval_level", next_level)
		_set_if_has(doc, "owner_stage_started_on", now_datetime())
		doc.status = "Open"
		doc.flags.ignore_validate = True  # only moves the leave to the next approver; HRMS checks must not block it
		doc.save(ignore_permissions=True)
		_notify_stage_advance(doc, employee_doc, "Department Head", approver_name, next_status)
		frappe.db.commit()
		return _ok({"approval_status": next_status}, "Approved by Department Head — pending {0}.".format(next_label))
	if level_label == "MD":
		_set_if_has(doc, "owner_approved_by", user)
		_set_if_has(doc, "owner_approved_on", now_datetime())
		if remarks:
			_set_if_has(doc, "md_approval_remarks", remarks)
		doc.jew_hrms_approval_status = APPROVAL_STATUSES["pending_hr"]
		_set_if_has(doc, "current_approval_level", LEAVE_LEVELS["hr"])
		doc.status = "Open"
		doc.flags.ignore_validate = True  # only moves the leave to the next approver; HRMS checks must not block it
		doc.save(ignore_permissions=True)
		_notify_stage_advance(doc, employee_doc, "MD", approver_name, APPROVAL_STATUSES["pending_hr"])
		frappe.db.commit()
		return _ok({"approval_status": APPROVAL_STATUSES["pending_hr"]}, "Approved by MD — pending HR.")
	# HR — final
	_set_if_has(doc, "hr_approved_by", user)
	_set_if_has(doc, "hr_approved_on", now_datetime())
	_set_if_has(doc, "final_approved_by", user)
	_set_if_has(doc, "final_approved_on", now_datetime())
	if remarks:
		_set_if_has(doc, "hr_approval_remarks", remarks)
	doc.jew_hrms_approval_status = APPROVAL_STATUSES["approved"]
	_set_if_has(doc, "current_approval_level", LEAVE_LEVELS["completed"])
	doc.status = "Approved"
	# Dept Head / sole approver has no submit right on Leave Application: without this the
	# submit raised PermissionError mid-save and the fallback save hit a TimestampMismatch,
	# so the decision was never stored (leave stayed Pending).
	doc.flags.ignore_permissions = True
	doc.validate_attendance = lambda: None  # approver decides even if the day already has a check-in (HRMS then marks it On Leave)
	try:
		if doc.docstatus == 0:
			doc.submit()
		else:
			doc.save(ignore_permissions=True)
	except Exception:
		doc.save(ignore_permissions=True)
	_notify_final_approval(doc, employee_doc, approver_name)
	frappe.db.commit()
	return _ok({"approval_status": APPROVAL_STATUSES["approved"]}, "Leave approved (final).")


@frappe.whitelist()
def reject_leave(name=None, remarks=None):
	"""Reject at the current stage. Records rejecting user/level/date + reason, emails
	the applicant with the reason. Authorised like approve_leave."""
	_require_login()
	if not remarks:
		return _fail("Reject Reason required.", "reject_reason_required")
	doc = frappe.get_doc("Leave Application", name)
	status = _leave_approval_status(doc)
	if doc.docstatus == 2 or status in (APPROVAL_STATUSES["approved"], APPROVAL_STATUSES["cancelled"]) or str(doc.status) in ("Approved", "Cancelled", "Rejected"):
		return _fail("This leave is already finalised.", "already_finalised")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	user = frappe.session.user
	actor = _leave_stage_actor(status, user, employee_doc, name=doc.name)
	if not actor:
		return _fail("You cannot reject this leave at its current stage.", "permission_denied")
	level_label = actor[0]
	rejected_status = {
		"Department Head": APPROVAL_STATUSES["rejected_dept_head"],
		"MD": APPROVAL_STATUSES["rejected_md"],
		"HR": APPROVAL_STATUSES["rejected_hr"],
	}.get(level_label, APPROVAL_STATUSES["rejected"])
	doc.status = "Rejected"
	_set_if_has(doc, "jew_hrms_approval_status", rejected_status)
	_set_if_has(doc, "current_approval_level", LEAVE_LEVELS["rejected"])
	_set_if_has(doc, "reject_reason", remarks)
	_set_if_has(doc, "rejected_by", user)
	_set_if_has(doc, "rejection_level", level_label)
	_set_if_has(doc, "rejection_date", now_datetime())
	# Stock HRMS's own list view indicator shows "Draft" instead of the real status
	# whenever a submittable doc claims Approved/Rejected but is still docstatus=0 -
	# submit it (same as approve_leave's final branch) so Desk actually shows
	# "Rejected", not "Draft". Safe: HRMS's on_submit only deducts leave balance /
	# touches Attendance when status == "Approved", and explicitly supports
	# submitting a "Rejected" leave (its own on_submit only rejects Open/Cancelled).
	# Dept Head / sole approver has no submit right on Leave Application: without this the
	# submit raised PermissionError mid-save and the fallback save hit a TimestampMismatch,
	# so the decision was never stored (leave stayed Pending).
	doc.flags.ignore_permissions = True
	doc.flags.ignore_validate = True  # a rejection must never be blocked by HRMS checks (attendance already marked, balance, ...)
	try:
		if doc.docstatus == 0:
			doc.submit()
		else:
			doc.save(ignore_permissions=True)
	except Exception:
		doc.save(ignore_permissions=True)
	_notify_rejection(doc, employee_doc, level_label, remarks)
	frappe.db.commit()
	return _ok(message="Leave rejected")


@frappe.whitelist()
def get_on_leave_today(on_date=None):
	"""Employees on approved leave for the given day (default today).
	Admin / HR / Owner see everyone; a department head sees only their own team.
	Used by the mobile Admin dashboard."""
	_require_login()
	is_admin_access = _can_access_admin()
	is_dept_head = _is_any_dept_head()
	viewer = _attendance_viewer_ids()   # 16 Dec 2026: a view-only staff list sees its own staff on leave
	if not (is_admin_access or is_dept_head or viewer):
		frappe.throw(_("Permission denied"), frappe.PermissionError)
	day = getdate(on_date or today())
	rows = frappe.get_all(
		"Leave Application",
		filters={"from_date": ["<=", day], "to_date": [">=", day], "docstatus": ["<", 2]},
		fields=["name", "employee", "employee_name", "leave_type", "from_date", "to_date", "half_day", "status"],
		order_by="from_date asc",
		limit_page_length=0,
		ignore_permissions=True,
	)
	result = []
	for r in rows:
		approved = str(r.get("status") or "").lower() == "approved"
		if not approved:
			approved = str(frappe.db.get_value("Leave Application", r.name, "jew_hrms_approval_status") or "").lower() == "approved"
		if not approved:
			continue
		in_list = r.employee in viewer
		if not is_admin_access and not in_list and not _can_manage_employee(r.employee):
			continue
		if not in_list and not _in_hod_scope(r.employee):
			continue
		result.append({
			"employee": r.employee,
			"employee_name": r.employee_name or r.employee,
			"department": frappe.db.get_value("Employee", r.employee, "department"),
			"leave_type": r.leave_type,
			"from_date": str(r.from_date),
			"to_date": str(r.to_date),
			"half_day": r.half_day,
		})
	return _ok({"on_leave": result, "count": len(result), "date": str(day)})


# HR categorises a whole leave as CL / PL / LWP in one click. Re-books the
# Leave Application under the chosen paid type (deducting that balance), or
# leaves it unpaid for LWP. Admin/HR/Owner only.
LEAVE_CATEGORY_MAP = {
	"CL": "Casual Leave", "Casual Leave": "Casual Leave",
	"PL": "Privilege Leave", "Privilege Leave": "Privilege Leave",
	"LWP": "Leave Without Pay", "Leave Without Pay": "Leave Without Pay",
}


@frappe.whitelist()
def categorise_leave(leave=None, category=None):
	_require_admin()
	if not leave or not category:
		return _fail("Leave and category are required.", "validation_error")
	target = LEAVE_CATEGORY_MAP.get(str(category).strip())
	if not target or not frappe.db.exists("Leave Type", target):
		return _fail("Unknown or missing leave type for this category.", "validation_error")
	src = frappe.get_doc("Leave Application", leave)
	if not _in_hod_scope(src.employee):
		return _fail("You do not have permission for this employee.", "permission_denied")
	if src.leave_type == target:
		return _ok({"leave_application": src.name, "leave_type": target}, f"Already marked as {target}.")
	payload = {
		"employee": src.employee, "leave_type": target,
		"from_date": src.from_date, "to_date": src.to_date,
		"half_day": src.half_day, "half_day_date": src.get("half_day_date"),
		"description": src.description,
	}
	try:
		if src.docstatus == 1:
			src.cancel()
		elif src.docstatus == 0:
			frappe.delete_doc("Leave Application", src.name, ignore_permissions=True)
		new = frappe.new_doc("Leave Application")
		new.update({k: v for k, v in payload.items() if v not in (None, "")})
		new.status = "Approved"
		_set_if_has(new, "jew_hrms_approval_status", APPROVAL_STATUSES["approved"])
		new.insert(ignore_permissions=True)
		new.submit()
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		return _fail(f"Could not mark as {target}. The employee may not have enough {target} balance.", "categorise_failed")
	return _ok({"leave_application": new.name, "leave_type": target}, f"Leave marked as {target}.")


@frappe.whitelist()
def get_notifications():
	_require_login()
	employee = _get_employee_for_user()
	items = []
	if employee and frappe.db.exists("DocType", "JEW HRMS Notification"):
		items.extend(frappe.get_list(
			"JEW HRMS Notification",
			filters={"employee": employee.name},
			fields=["name", "notification_type as type", "title", "message", "creation", "is_read", "reference_doctype", "reference_name"],
			order_by="creation desc",
			limit_page_length=50,
			ignore_permissions=True,
		))
		# live state of the leave / on duty / late-early / regularization each one points to: an approval request that was
		# approved or rejected (from the app, e-mail or Desk) shows that instead of still looking open
		states = _approval_ref_states(items)
		# the full request under every notification that points to one (approver notifications made since 27-11-2026
		# already carry it in the message itself - those are left as they are)
		dets = _approval_ref_details(items, employee.name)
		for n in items:
			key = (n.get("reference_doctype"), n.get("reference_name"))
			s = states.get(key)
			if s:
				n["ref_state"], n["ref_tone"] = s
				n["done"] = 0 if s[1] == "pend" else 1
			if dets.get(key) and not str(n.get("message") or "").startswith("Employee:"):
				n["details"] = dets[key]
	if employee and not _active_face(employee.name):
		items.append({"type": "warning", "title": "Face not registered", "message": "Ask HR to register your face before marking attendance."})
	if employee and not _assigned_locations(employee.name) and not _location_optional(employee.name):
		items.append({"type": "warning", "title": "Location not assigned", "message": "Ask HR to assign an attendance geofence."})
	return _ok({"notifications": items})


@frappe.whitelist()
def get_shift_policies():
	_require_admin()
	if not frappe.db.exists("DocType", "JEW Shift Attendance Policy"):
		return _ok({"policies": []})
	policies = frappe.get_list(
		"JEW Shift Attendance Policy",
		fields=["name", "shift_name", "shift_start_time", "shift_end_time", "full_day_minimum_hours", "half_day_minimum_hours", "late_coming_grace_minutes", "early_going_grace_minutes", "attendance_login_grace_minute", "attendance_logout_grace_minute", "is_active"],
		order_by="modified desc",
		ignore_permissions=True,
	)
	return _ok({"policies": policies})


@frappe.whitelist()
def save_shift_policy(**kwargs):
	_require_admin()
	if not frappe.db.exists("DocType", "JEW Shift Attendance Policy"):
		return _fail("Shift policy is not configured. Please contact HR/Admin.", "shift_policy_missing")
	name = kwargs.get("name")
	doc = frappe.get_doc("JEW Shift Attendance Policy", name) if name else frappe.new_doc("JEW Shift Attendance Policy")
	for field in (
		"shift_name",
		"shift_start_time",
		"shift_end_time",
		"break_minutes",
		"full_day_minimum_hours",
		"half_day_minimum_hours",
		"late_coming_grace_minutes",
		"early_going_grace_minutes",
		"attendance_login_grace_minute",
		"attendance_logout_grace_minute",
		"max_late_coming_allowed_per_month",
		"max_early_going_allowed_per_month",
		"max_short_hours_allowed_per_month",
		"action_after_late_limit",
		"action_after_early_limit",
		"action_after_short_hours_limit",
		"is_active",
	):
		if field in kwargs:
			doc.set(field, kwargs.get(field))
	if not doc.shift_name:
		return _fail("Shift name is required.", "validation_error")
	for field in ("action_after_late_limit", "action_after_early_limit", "action_after_short_hours_limit"):
		if doc.get(field) and doc.get(field) not in POLICY_ACTIONS:
			return _fail("Invalid policy action.", "validation_error")
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return _ok({"policy": _policy_payload(doc)}, "Shift policy saved")


@frappe.whitelist()
def evaluate_attendance_policy(employee=None, attendance_date=None, in_time=None, out_time=None):
	if employee and _is_approver() and _in_hod_scope(employee):
		doc = frappe.get_doc("Employee", employee)
	else:
		doc = _require_employee(employee) if employee else _get_current_employee()
	result = _evaluate_attendance_policy(doc.name, attendance_date, in_time, out_time, doc.get("default_shift"))
	return _ok({"result": result})


@frappe.whitelist()
def mark_missing_out_regularization(employee=None, attendance_date=None):
	_require_admin()
	if employee and not _in_hod_scope(employee):
		return _fail("You do not have permission for this employee.", "permission_denied")
	employee_doc = frappe.get_doc("Employee", employee) if employee else _get_current_employee()
	attendance_date = getdate(attendance_date or today())
	checkins = frappe.get_list(
		"Employee Checkin",
		filters={"employee": employee_doc.name, "time": ["between", [f"{attendance_date} 00:00:00", f"{attendance_date} 23:59:59"]]},
		fields=["name", "log_type", "time"],
		order_by="time asc",
		ignore_permissions=True,
	)
	in_time = next((row.time for row in checkins if row.log_type == "IN"), None)
	out_time = next((row.time for row in reversed(checkins) if row.log_type == "OUT"), None)
	if in_time and not out_time:
		name = _create_regularization(employee_doc.name, attendance_date, "Missing Mark Out", in_time, None, None, "Regularization Required")
		frappe.db.commit()
		return _ok({"regularization": name}, "Regularization pending")
	return _ok({"regularization": None}, "No missing mark out found")


def _approval_context(employee, att_date=None, month_stats=True):
	"""Everything an approver (Department Head / HOD / HR) needs to judge a leave / late-early / regularization request at a glance:
	who the employee is, the shift and its timing, the day's actual IN / OUT punches and this month's late / early / half-day record.
	Best-effort - never raises."""
	ctx = {}
	try:
		e = frappe.db.get_value("Employee", employee, ["designation", "department", "branch", "custom_project", "default_shift"], as_dict=True) or {}
		proj = None
		if e.get("custom_project"):
			proj = frappe.db.get_value("Project", e.get("custom_project"), "project_name") or e.get("custom_project")
		ctx.update({"ctx_designation": e.get("designation"), "ctx_department": e.get("department"), "ctx_branch": e.get("branch"), "ctx_project": proj})
		shift = e.get("default_shift")
		if shift:
			label = shift
			pol = frappe.db.get_value("JEW Shift Attendance Policy", {"shift_name": shift, "is_active": 1}, ["shift_start_time", "shift_end_time"], as_dict=True)
			if pol:
				st, en = _parse_time(pol.shift_start_time, None), _parse_time(pol.shift_end_time, None)
				if st and en:
					label = "{0} ({1} - {2})".format(shift, st.strftime("%H:%M"), en.strftime("%H:%M"))
			ctx["ctx_shift"] = label
		if att_date:
			d = getdate(att_date)
			rows = frappe.db.sql("select log_type, time from `tabEmployee Checkin` where employee=%s and date(time)=%s order by time", (employee, d), as_dict=True)
			ins = [r.time for r in rows if r.log_type == "IN"]
			outs = [r.time for r in rows if r.log_type == "OUT"]
			ctx["ctx_punch_in"] = ins[0].strftime("%H:%M") if ins else None
			ctx["ctx_punch_out"] = outs[-1].strftime("%H:%M") if outs else None
		if month_stats:
			d0 = getdate(att_date) if att_date else getdate(today())
			first = d0.replace(day=1)
			r = frappe.db.sql("select ifnull(sum(late_entry),0), ifnull(sum(early_exit),0), ifnull(sum(status='Half Day'),0), ifnull(sum(status='Absent'),0) "
			                  "from tabAttendance where employee=%s and docstatus=1 and attendance_date between %s and %s", (employee, first, d0))
			if r:
				ctx["ctx_month"] = {"month": first.strftime("%b %Y"), "late": int(r[0][0]), "early": int(r[0][1]), "half_day": int(r[0][2]), "absent": int(r[0][3])}
	except Exception:
		pass
	return ctx


@frappe.whitelist()
def get_regularizations(status="Pending"):
	_require_approver()
	if not frappe.db.exists("DocType", "JEW Attendance Regularization"):
		return _ok({"regularizations": []})
	filters = {}
	if status:
		filters["status"] = status
	scope = _hod_scope()
	if scope is not None:
		filters["employee"] = ["in", sorted(scope) or ["__none__"]]
	rows = frappe.get_list(
		"JEW Attendance Regularization",
		filters=filters,
		fields=["name", "employee", "attendance_date", "issue_type", "in_time", "out_time", "working_hours", "policy_action", "status", "remarks", "creation", "requested_by"],
		order_by="attendance_date desc, modified desc",
		limit_page_length=100,
		ignore_permissions=True,
	)
	# JEW Attendance Regularization has no employee_name field of its own (unlike Leave
	# Application) - look it up so HR sees who a request is for, not just the raw ID.
	names = {r["employee"] for r in rows if r.get("employee")}
	name_map = {}
	if names:
		name_map = {
			e.name: e.employee_name
			for e in frappe.get_all("Employee", filters={"name": ["in", list(names)]}, fields=["name", "employee_name"])
		}
	for r in rows:
		r["employee_name"] = name_map.get(r.get("employee")) or r.get("employee")
		r.update(_approval_context(r.get("employee"), r.get("attendance_date")))
	rows = [r for r in rows if _sole_visible(r.get("employee"), name=r.get("name"))]   # sole-approver employees: only their approver sees the request
	rows = [r for r in rows if _in_hod_scope(r.get("employee"))]   # HOD with the Admin role: only his own staff
	return _ok({"regularizations": rows})


@frappe.whitelist()
def get_regularization_detail(name=None):
	"""Single-record fetch for deep-linking straight from the HR notification email
	to the ONE request it's about, instead of landing on the full pending queue."""
	_require_approver()
	if not name or not frappe.db.exists("JEW Attendance Regularization", name):
		return _fail("Regularization request not found.", "not_found")
	doc = frappe.get_doc("JEW Attendance Regularization", name)
	if not _sole_visible(doc.employee, name=doc.name) or not _in_hod_scope(doc.employee):
		return _fail("You do not have permission.", "permission_denied")
	row = {
		"name": doc.name, "employee": doc.employee, "attendance_date": doc.attendance_date,
		"issue_type": doc.issue_type, "in_time": doc.in_time, "out_time": doc.out_time,
		"working_hours": doc.working_hours, "policy_action": doc.policy_action,
		"status": doc.status, "remarks": doc.remarks, "creation": doc.creation, "requested_by": doc.requested_by,
	}
	row["employee_name"] = frappe.db.get_value("Employee", doc.employee, "employee_name") or doc.employee
	row.update(_approval_context(doc.employee, doc.attendance_date))
	return _ok({"regularization": row})


REGULARIZATION_ATTENDANCE_OUTCOME = {
	# action -> (Attendance.status, late_entry, early_exit). "Rejected" and "Marked LWP"
	# both land on Absent - the excuse wasn't accepted (or was, but unpaid), so the
	# missing check-in/out stands as an unpaid absence either way. "Checked In" maps
	# to None - it only fabricates the missing punch, it never touches Attendance;
	# the employee's own real Check-Out later runs the same policy evaluation as any
	# normal day and finalizes Attendance then, same as everyone else.
	"Checked In": (None, False, False),
	"Approved as Check-Out": ("Present", False, False),
	"Approved as Present": ("Present", False, False),
	"Marked Half Day": ("Half Day", False, False),
	"Marked LWP": ("Absent", False, False),
	"Marked Late Coming": ("Present", True, False),
	"Marked Early Going": ("Present", False, True),
	"Rejected": ("Absent", False, False),
}


def _sync_attendance_for_regularization_decision(doc, status, late_entry=False, early_exit=False):
	"""Make the day's real Attendance record match what HR just decided on this
	regularization request - deciding the REQUEST alone doesn't fix the actual
	(payroll-relevant) attendance unless this also runs. Creates the Attendance if
	none exists yet (the usual case for a self-raised request); updates it in place
	if one already exists (e.g. the auto-detection engine's optimistic Present mark).
	Best-effort - never raises, so it can never block the decision itself."""
	try:
		attendance_date = getdate(doc.attendance_date)
		meta = frappe.get_meta("Attendance")
		existing = frappe.db.get_value(
			"Attendance", {"employee": doc.employee, "attendance_date": attendance_date, "docstatus": ["<", 2]}, "name"
		)
		if existing:
			updates = {"status": status}
			if meta.has_field("late_entry"):
				updates["late_entry"] = 1 if late_entry else 0
			if meta.has_field("early_exit"):
				updates["early_exit"] = 1 if early_exit else 0
			frappe.db.set_value("Attendance", existing, updates, update_modified=False)
			return existing
		emp = frappe.db.get_value("Employee", doc.employee, ["company", "status"], as_dict=True) or frappe._dict()
		if emp.get("status") and emp.status != "Active":
			return None
		att = frappe.new_doc("Attendance")
		att.employee = doc.employee
		if emp.get("company"):
			att.company = emp.company
		att.attendance_date = attendance_date
		att.status = status
		if late_entry and meta.has_field("late_entry"):
			att.late_entry = 1
		if early_exit and meta.has_field("early_exit"):
			att.early_exit = 1
		att.insert(ignore_permissions=True)
		att.submit()
		return att.name
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS regularization decision -> attendance sync failed")
		return None


@frappe.whitelist()
def _has_real_checkin(employee, attendance_date, log_type):
	return bool(frappe.db.exists("Employee Checkin", {
		"employee": employee,
		"time": ["between", [f"{attendance_date} 00:00:00", f"{attendance_date} 23:59:59"]],
		"log_type": log_type,
	}))


def _create_missing_checkin(employee, when, log_type):
	checkin = frappe.new_doc("Employee Checkin")
	checkin.employee = employee
	checkin.log_type = log_type
	checkin.time = get_datetime(when)
	checkin.insert(ignore_permissions=True)
	return checkin.name


# Actions that mean HR actually accepted the employee was AT WORK (as opposed to
# Rejected, or Marked LWP - an unpaid absence) - only these should ever fabricate a
# real Employee Checkin punch for a day the employee genuinely missed one.
PRESENCE_ACCEPTING_ACTIONS = {"Checked In", "Approved as Check-Out", "Approved as Present", "Marked Half Day", "Marked Late Coming", "Marked Early Going"}


@frappe.whitelist()
def decide_regularization(name=None, action=None, remarks=None, manual_in_time=None, manual_out_time=None):
	_require_admin()
	if not name or not action:
		return _fail("Regularization and action are required.", "validation_error")
	if action == "Marked LWP" and not _is_owner():
		return _fail("You do not have permission.", "permission_denied")
	if action not in REGULARIZATION_ATTENDANCE_OUTCOME:
		return _fail("Invalid regularization action.", "validation_error")
	doc = frappe.get_doc("JEW Attendance Regularization", name)
	if not _sole_visible(doc.employee, name=doc.name):
		return _fail("This employee's requests are decided only by their assigned approver.", "permission_denied")
	if not _in_hod_scope(doc.employee):
		return _fail("You do not have permission for this employee.", "permission_denied")
	if action == "Rejected" and not remarks:
		return _fail("Reject Reason required.", "reject_reason_required")

	# Deciding "Present" (or Half Day/Late/Early) for a Missing Mark In/Out issue
	# must actually create the real Employee Checkin punch that was missing - not
	# just flip the summary Attendance status to Present with no underlying
	# check-in/check-out event on record. Only do this once (skip if a real punch
	# already exists for that side, e.g. a "Missing Mark Out" case already has its
	# real IN checkin from earlier in the day).
	if action in PRESENCE_ACCEPTING_ACTIONS:
		needs_in = doc.issue_type in ("Missing Mark In", "Missing Mark In & Out", "Missing Mark In (Half Day)") and not _has_real_checkin(doc.employee, doc.attendance_date, "IN")
		needs_out = doc.issue_type in ("Missing Mark Out", "Missing Mark In & Out", "Missing Mark Out (Half Day)") and not _has_real_checkin(doc.employee, doc.attendance_date, "OUT")

		# For the dedicated self-service "Missing Mark ..." issue types, auto-derive
		# the missing punch's time from the employee's own shift policy instead of
		# requiring HR to type an exact time - there's nothing to verify here (the day
		# is being accepted as worked), so the shift's own official start/end time is
		# the correct, unambiguous value. manual_in_time/manual_out_time, if the
		# caller DID pass them, still take priority over this auto-fill.
		if (needs_in and not manual_in_time) or (needs_out and not manual_out_time):
			checkin_shift = frappe.db.get_value("Employee Checkin", {
				"employee": doc.employee,
				"time": ["between", [f"{doc.attendance_date} 00:00:00", f"{doc.attendance_date} 23:59:59"]],
			}, "shift")
			shift_policy = _get_active_policy(employee=doc.employee, shift=checkin_shift)
			if needs_in and not manual_in_time and shift_policy:
				manual_in_time = f"{doc.attendance_date} {frappe.utils.get_time(shift_policy.shift_start_time)}"
			if needs_out and not manual_out_time and shift_policy:
				manual_out_time = f"{doc.attendance_date} {frappe.utils.get_time(shift_policy.shift_end_time)}"

		if needs_in and not manual_in_time:
			return _fail("Please provide the actual Check-In time.", "manual_in_time_required")
		if needs_out and not manual_out_time:
			return _fail("Please provide the actual Check-Out time.", "manual_out_time_required")
		if needs_in:
			_create_missing_checkin(doc.employee, manual_in_time, "IN")
		if needs_out:
			_create_missing_checkin(doc.employee, manual_out_time, "OUT")

	if manual_in_time:
		doc.in_time = get_datetime(manual_in_time)
	if manual_out_time:
		doc.out_time = get_datetime(manual_out_time)
	doc.status = action
	doc.approved_by = frappe.session.user
	emp_reason = _employee_reason_of(doc.remarks)   # keep the employee's own reason next to the decision note
	doc.remarks = "\n".join(x for x in (EMPLOYEE_REASON_PREFIX + emp_reason if emp_reason else "", remarks or "") if x) if emp_reason else remarks
	doc.save(ignore_permissions=True)
	att_status, late_entry, early_exit = REGULARIZATION_ATTENDANCE_OUTCOME[action]
	# HR rule (site_config jew_regularization_always_present): whoever's regularization is accepted is marked PRESENT - the Late Coming /
	# Early Going / Half Day choices stay on the request as the reason but never turn the day into a Half Day. LWP and Reject are unchanged.
	if cint(_hr_rule("mark.always_present", frappe.conf.get("jew_regularization_always_present"))) and action in ("Marked Half Day", "Marked Late Coming", "Marked Early Going"):
		att_status = "Present"
	if att_status:
		attendance_name = _sync_attendance_for_regularization_decision(doc, att_status, late_entry, early_exit)
		if attendance_name and not doc.linked_attendance:
			frappe.db.set_value("JEW Attendance Regularization", doc.name, "linked_attendance", attendance_name, update_modified=False)
	_safe_insert_notification(doc.employee, "Regularization updated", f"{doc.issue_type}: {action}", "Info", "JEW Attendance Regularization", doc.name)
	frappe.db.commit()
	return _ok({"regularization": doc.name, "status": doc.status}, "Regularization updated")


def _regularization_request_email_context(doc, employee_doc):
	site = frappe.utils.get_url() + "/jew-hrms/m"
	return {
		"employee_name": employee_doc.employee_name or employee_doc.name,
		"employee_id": employee_doc.name,
		"department": employee_doc.get("department") or "-",
		"issue_type": doc.issue_type,
		"attendance_date": _fmt_dmy(doc.attendance_date),
		"reason": doc.remarks or "",
		"request_id": doc.name,
		"company_name": employee_doc.get("company") or "Jain Engineering Works (India) Private Limited",
		"app_link": "{0}?view=regularization&name={1}".format(site, doc.name),
	}


def _send_regularization_request_email(doc, employee_doc, reason_added=False):
	"""Email HR that a self-service Attendance Regularization request is pending
	their review, and tell the employee's HOD (Department Head + the HOD of his project) in the app / Desk bell with the
	whole request incl. the reason. reason_added=True: the employee just wrote the reason for a system-flagged problem.
	Best-effort — never breaks the request call."""
	sole = _sole_approver(doc.employee, doc.name)
	recipients = [sole] if sole else _hr_emails()
	who = employee_doc.employee_name or employee_doc.name
	msg = ("{0} gave the reason for {1} on {2} - needs your review." if reason_added else "{0}: {1} on {2} needs your review.").format(
		who, doc.issue_type, _fmt_dmy(doc.attendance_date))
	reason_text = _employee_reason_of(doc.get("remarks")) or doc.get("remarks")
	if recipients:
		if not reason_added:
			ctx = _regularization_request_email_context(doc, employee_doc)
			_send_template_email(recipients, "Attendance Regularization - HR Request", ctx, doc)
		_desk_bell_notify(recipients, doc, msg + _reason_tail(reason_text))
		_notify_approver_employees(recipients, doc, "Regularization approval needed", _approval_details(doc, employee_doc, "your review"))
	if sole:
		return   # sole-approver employees: only that approver hears about it
	low = {r.lower() for r in recipients if r}
	hods = [h for h in _hod_emails_for(employee_doc) if h.lower() not in low]
	if hods:
		pending = _pending_with_text("JEW Attendance Regularization", doc, employee_doc)
		hmsg = ("{0} (your staff) gave the reason for {1} on {2}." if reason_added else "{0} (your staff) asked for regularization: {1} on {2}.").format(
			who, doc.issue_type, _fmt_dmy(doc.attendance_date))
		_desk_bell_notify(hods, doc, hmsg + _reason_tail(reason_text))
		_notify_approver_employees(hods, doc, "Regularization reason - your staff" if reason_added else "Regularization request - your staff",
		                           _approval_details(doc, employee_doc, pending))


@frappe.whitelist()
def request_attendance_regularization(attendance_date=None, issue_type=None, reason=None):
	"""Employee self-service: raise a regularization request for a day they missed
	check-in / check-out. Lands in the same HR 'Regularization' queue as system-flagged
	issues (get_regularizations / decide_regularization). Validation (issue type,
	reason required, no future dates, one active request per day), forcing the
	initial Pending status, and the HR email are all handled by the doctype's own
	before_insert/after_insert (see jew_attendance_regularization.py) — the SAME path
	Desk's native 'New JEW Attendance Regularization' form goes through, so a request
	raised from Desk behaves identically to one raised from the app."""
	employee = _get_current_employee()
	if not attendance_date or not issue_type:
		return _fail("Attendance date and issue type are required.", "validation_error")
	_rule_block = _rules_fire("Regularization request", employee.name, lambda: _re().request_context(
		employee.name, "regularization", attendance_date))
	if _rule_block:
		return _fail(_rule_block, "blocked_by_rule")
	doc = frappe.new_doc("JEW Attendance Regularization")
	doc.employee = employee.name
	doc.attendance_date = attendance_date
	doc.issue_type = issue_type
	doc.remarks = reason
	try:
		doc.insert(ignore_permissions=True)
	except frappe.ValidationError as exc:
		return _fail(str(exc), "validation_error")
	frappe.db.commit()
	return _ok({"name": doc.name}, "Regularization request submitted")


@frappe.whitelist()
def get_my_regularizations():
	"""Only requests the employee actually raised themselves - "Late Arrival" /
	plain "Late Coming" / plain "Early Going" (and the other purely-automatic
	issue types) are the system's own silent policy checks, never something an
	employee applied for, so they don't belong on this screen even though they
	live in the same doctype. See SELF_SERVICE_ISSUE_TYPES for the exact list of
	issue types an employee can actually self-raise.

	"Missing Mark Out" needs a second check on top of that: it's the one
	self-raisable type process_missing_attendance's own IN-only safety net ALSO
	auto-creates on its own (as "Administrator", since that's a scheduled job) -
	excluding requested_by == "Administrator" catches that case. This is more
	reliable than matching the auto-creation's remarks text, because HR deciding
	the request overwrites remarks with their own note (often blank with the
	single-click Approve flow) but never touches requested_by."""
	from jew_hrms_mobile.jew_hrms_mobile.doctype.jew_attendance_regularization.jew_attendance_regularization import SELF_SERVICE_ISSUE_TYPES
	employee = _get_current_employee()
	rows = frappe.get_list(
		"JEW Attendance Regularization",
		filters={
			"employee": employee.name,
			"issue_type": ["in", list(SELF_SERVICE_ISSUE_TYPES)],
			"requested_by": ["!=", "Administrator"],
		},
		fields=["name", "attendance_date", "issue_type", "in_time", "out_time", "policy_action", "status", "remarks"],
		order_by="attendance_date desc, modified desc",
		limit_page_length=100,
		ignore_permissions=True,
	)
	for r in rows:
		r["pending_with"] = _pending_with_text("JEW Attendance Regularization", r, employee)
	# Problems the SYSTEM flagged for this employee (missed punch, short hours ...) that still wait for HR: the employee
	# can write the reason for each one here (add_regularization_reason) - it then goes to HR and his HOD with that reason.
	own = {r["name"] for r in rows}
	needs = frappe.get_list(
		"JEW Attendance Regularization",
		filters={"employee": employee.name, "status": "Pending", "attendance_date": [">=", add_days(today(), -45)]},
		fields=["name", "attendance_date", "issue_type", "in_time", "out_time", "working_hours", "policy_action", "status", "remarks"],
		order_by="attendance_date desc", limit_page_length=60, ignore_permissions=True,
	)
	needs = [r for r in needs if r["name"] not in own]
	for r in needs:
		r["employee_reason"] = _employee_reason_of(r.get("remarks"))
		r["pending_with"] = _pending_with_text("JEW Attendance Regularization", r, employee)
	return _ok({"regularizations": rows, "needs_reason": needs})


EMPLOYEE_REASON_PREFIX = "Employee reason: "


def _employee_reason_of(remarks):
	for line in str(remarks or "").splitlines():
		if line.startswith(EMPLOYEE_REASON_PREFIX):
			return line[len(EMPLOYEE_REASON_PREFIX):].strip()
	return ""


@frappe.whitelist(methods=["POST"])
def add_regularization_reason(name=None, reason=None):
	"""Employee writes WHY for a problem the system flagged on his attendance (missed punch, short hours ...). Stored on the
	request ("Employee reason: ..." line + timeline comment) and sent to HR and his HOD with the full details."""
	import re
	employee = _get_current_employee()
	reason = re.sub(r"\s+", " ", str(reason or "")).strip()
	if not name or not frappe.db.exists("JEW Attendance Regularization", name):
		return _fail("Request not found.", "not_found")
	if len(reason) < 3:
		return _fail("Please write the reason.", "validation_error")
	doc = frappe.get_doc("JEW Attendance Regularization", name)
	if doc.employee != employee.name:
		return _fail("You do not have permission.", "permission_denied")
	if (doc.status or "Pending") != "Pending":
		return _fail("This request has already been decided.", "invalid_status")
	rest = [l for l in str(doc.remarks or "").splitlines() if l.strip() and not l.startswith(EMPLOYEE_REASON_PREFIX)]
	doc.remarks = "\n".join([EMPLOYEE_REASON_PREFIX + reason[:500]] + rest)
	doc.save(ignore_permissions=True)
	try:
		doc.add_comment("Comment", "Reason by employee: " + frappe.utils.escape_html(reason[:500]))
	except Exception:
		pass
	frappe.db.commit()
	try:
		_send_regularization_request_email(doc, employee, reason_added=True)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS regularization reason notify failed")
	return _ok({"name": doc.name}, "Reason sent")


@frappe.whitelist()
def get_my_decisions(month=None):
	"""'Mere dwara kya diya gaya' - one month of everything the logged-in approver decided: leaves approved / rejected,
	attendance he marked Present / Absent / Half Day, regularizations, Late / Early and On Duty requests he decided."""
	import re
	_require_login()
	u = frappe.session.user
	if not (_is_any_dept_head(u) or _can_access_admin(u) or _od_is_approver(u)):
		return _fail("You do not have permission.", "permission_denied")
	try:
		first = getdate((month or today()[:7]) + "-01")
	except Exception:
		return _fail("Month must be YYYY-MM.", "validation_error")
	last = get_last_day(first)
	lo, hi = "{0} 00:00:00".format(first), "{0} 23:59:59".format(last)
	me = list({u, frappe.db.get_value("User", u, "email") or u})
	names = {}

	def ename(emp):
		if emp not in names:
			names[emp] = frappe.db.get_value("Employee", emp, ["employee_name", "designation"], as_dict=True) or frappe._dict()
		return names[emp]

	def when(v):
		return get_datetime(v).strftime("%d/%m/%Y %H:%M") if v else ""

	out = {"leave": [], "attendance": [], "regularization": [], "late_early": [], "on_duty": []}
	la = frappe.get_meta("Leave Application")
	for by, on, stage in (("dept_head_approved_by", "dept_head_approved_on", "Department Head"), ("owner_approved_by", "owner_approved_on", "MD"),
	                      ("hr_approved_by", "hr_approved_on", "HR")):
		if not (la.has_field(by) and la.has_field(on)):
			continue
		for r in frappe.get_all("Leave Application", filters={by: ["in", me], on: ["between", [lo, hi]]},
		                        fields=["name", "employee", "employee_name", "leave_type", "from_date", "to_date", "total_leave_days", "description", on + " as on"]):
			out["leave"].append({"name": r.name, "employee": r.employee, "employee_name": r.employee_name, "designation": ename(r.employee).designation or "",
				"action": "Approved", "stage": stage, "on": when(r.on), "what": "{0} · {1} to {2} ({3:g} d)".format(r.leave_type, _fmt_dmy(r.from_date), _fmt_dmy(r.to_date), flt(r.total_leave_days)),
				"note": (r.description or "")[:200]})
	if la.has_field("rejected_by"):
		on = "rejection_date" if la.has_field("rejection_date") else "modified"
		for r in frappe.get_all("Leave Application", filters={"rejected_by": ["in", me], on: ["between", [lo, hi]]},
		                        fields=["name", "employee", "employee_name", "leave_type", "from_date", "to_date", "total_leave_days", on + " as on"] + (["reject_reason"] if la.has_field("reject_reason") else [])):
			out["leave"].append({"name": r.name, "employee": r.employee, "employee_name": r.employee_name, "designation": ename(r.employee).designation or "",
				"action": "Rejected", "stage": "", "on": when(r.on), "what": "{0} · {1} to {2} ({3:g} d)".format(r.leave_type, _fmt_dmy(r.from_date), _fmt_dmy(r.to_date), flt(r.total_leave_days)),
				"note": (r.get("reject_reason") or "")[:200]})
	if frappe.db.exists("DocType", "JEW Attendance Modification Log"):
		for r in frappe.get_all("JEW Attendance Modification Log", filters={"modified_by_user": ["in", me], "modified_on": ["between", [lo, hi]]},
		                        fields=["employee", "employee_name", "attendance_date", "previous_status", "new_status", "change_type", "remarks", "modified_on"], order_by="modified_on desc"):
			out["attendance"].append({"employee": r.employee, "employee_name": r.employee_name, "designation": ename(r.employee).designation or "",
				"action": r.new_status or "", "on": when(r.modified_on), "what": "{0}: {1} → {2}".format(_fmt_dmy(r.attendance_date), r.previous_status or "-", r.new_status or "-"),
				"note": (r.remarks or "")[:200], "type": r.change_type or ""})
	elif frappe.get_meta("Attendance").has_field("jew_manual_by"):
		for r in frappe.get_all("Attendance", filters={"jew_manual_by": ["in", me], "jew_manual_on": ["between", [lo, hi]], "docstatus": 1},
		                        fields=["employee", "employee_name", "attendance_date", "status", "jew_manual_from_status", "jew_manual_remark", "jew_manual_on"]):
			out["attendance"].append({"employee": r.employee, "employee_name": r.employee_name, "designation": ename(r.employee).designation or "",
				"action": r.status, "on": when(r.jew_manual_on), "what": "{0}: {1} → {2}".format(_fmt_dmy(r.attendance_date), r.jew_manual_from_status or "-", r.status),
				"note": (r.jew_manual_remark or "")[:200], "type": ""})
	for r in frappe.get_all("JEW Attendance Regularization", filters={"approved_by": ["in", me], "modified": ["between", [lo, hi]]},
	                        fields=["name", "employee", "attendance_date", "issue_type", "status", "remarks", "modified"]):
		out["regularization"].append({"name": r.name, "employee": r.employee, "employee_name": ename(r.employee).employee_name or r.employee, "designation": ename(r.employee).designation or "",
			"action": "Rejected" if r.status == "Rejected" else (r.status or ""), "on": when(r.modified), "what": "{0}: {1}".format(_fmt_dmy(r.attendance_date), r.issue_type),
			"note": (r.remarks or "")[:200]})
	for by, on, stage in (("dept_head_approved_by", "dept_head_approved_on", "Department Head"), ("hr_approved_by", "hr_approved_on", "HR")):
		for r in frappe.get_all("JEW Late Early Application", filters={by: ["in", me], on: ["between", [lo, hi]]},
		                        fields=["name", "employee", "employee_name", "application_type", "application_date", "status", "remarks", "hr_approved_by", on + " as on"]):
			rejected = r.status == "Rejected" and (stage == "HR" or not r.hr_approved_by)
			out["late_early"].append({"name": r.name, "employee": r.employee, "employee_name": r.employee_name, "designation": ename(r.employee).designation or "",
				"action": "Rejected" if rejected else "Approved", "stage": stage, "on": when(r.on), "what": "{0} · {1}".format(r.application_type, _fmt_dmy(r.application_date)),
				"note": (r.remarks or "")[:200]})
	full = frappe.db.get_value("User", u, "full_name") or u
	for c in frappe.get_all("Comment", filters={"reference_doctype": "Attendance Request", "comment_type": "Info", "owner": ["in", me],
	                                            "content": ["like", "On Duty %"], "creation": ["between", [lo, hi]]},
	                        fields=["reference_name", "content", "creation"]):
		r = frappe.db.get_value("Attendance Request", c.reference_name, ["employee", "employee_name", "from_date", "to_date"], as_dict=True)
		if not r:
			continue
		txt = re.sub(r"<[^>]+>", " ", c.content or "")
		action = "Rejected" if " Rejected by " in txt else "Approved"
		out["on_duty"].append({"name": c.reference_name, "employee": r.employee, "employee_name": r.employee_name, "designation": ename(r.employee).designation or "",
			"action": action, "on": when(c.creation), "what": "On Duty · {0} to {1}".format(_fmt_dmy(r.from_date), _fmt_dmy(r.to_date)),
			"note": txt.split("Remarks:", 1)[1].strip()[:200] if "Remarks:" in txt else ""})
	for k in out:
		out[k].sort(key=lambda x: datetime.strptime(x["on"], "%d/%m/%Y %H:%M") if x.get("on") else datetime.min, reverse=True)
	att = out["attendance"]
	summary = {
		"leave_approved": sum(1 for x in out["leave"] if x["action"] == "Approved"),
		"leave_rejected": sum(1 for x in out["leave"] if x["action"] == "Rejected"),
		"marked_present": sum(1 for x in att if x["action"] == "Present"),
		"marked_absent": sum(1 for x in att if x["action"] == "Absent"),
		"marked_half_day": sum(1 for x in att if x["action"] == "Half Day"),
		"marked_other": sum(1 for x in att if x["action"] not in ("Present", "Absent", "Half Day")),
		"regularization_approved": sum(1 for x in out["regularization"] if x["action"] != "Rejected"),
		"regularization_rejected": sum(1 for x in out["regularization"] if x["action"] == "Rejected"),
		"late_early_approved": sum(1 for x in out["late_early"] if x["action"] == "Approved"),
		"late_early_rejected": sum(1 for x in out["late_early"] if x["action"] == "Rejected"),
		"on_duty_approved": sum(1 for x in out["on_duty"] if x["action"] == "Approved"),
		"on_duty_rejected": sum(1 for x in out["on_duty"] if x["action"] == "Rejected"),
	}
	return _ok({"month": str(first)[:7], "user_name": full, "summary": summary, **out})


# ---------------------------------------------------------------------------
# Monthly Salary Slip auto-generation. Reuses the "Attendance Based Salary
# Sheet" report's own, already-validated-against-real-data functions
# (compute_period_days / _simulate_gross_components / holiday & SSA lookups)
# instead of re-deriving the Present/Absent/CL/PL/LWP and gross-vs-earned
# formula a second time here - the report and this generator must never be
# able to silently disagree with each other about what a given employee's pay
# should be for a given month.
# ---------------------------------------------------------------------------

def _abs_report_module():
	from jew_hrms_mobile.jew_hrms_mobile.report.attendance_based_salary_sheet import attendance_based_salary_sheet
	return attendance_based_salary_sheet


def _default_salary_slip_period():
	"""The month that just ended - i.e. assumes "today" is its last day, which is
	true whenever this runs from the scheduled month-end job. Also used as the
	default for the manual preview/generate calls when no explicit dates are
	passed."""
	last_day = get_last_day(today())
	first_day = get_first_day(today())
	return first_day, last_day


def _plan_monthly_salary_slips(from_date, to_date):
	"""Per-employee plan for (from_date, to_date): either the day-counts a new
	Salary Slip would be built from, or a skip_reason explaining why none will
	be created for them. Purely read-only - makes no database changes, safe to
	call any time as a dry run."""
	abs_report = _abs_report_module()
	employees = frappe.get_all(
		"Employee",
		filters={"status": "Active"},
		fields=["name", "employee_name", "company", "holiday_list"],
	)
	plan = []
	emp_ids = [e.name for e in employees]
	if not emp_ids:
		return plan

	att_by_emp = abs_report._get_attendance_summary(from_date, to_date, emp_ids)
	leave_by_emp = abs_report._get_leave_summary(from_date, to_date, emp_ids)
	ssa_emps = abs_report._get_ssa_employees(to_date, emp_ids)
	total_days = date_diff(to_date, from_date) + 1
	holiday_cache = {}

	for emp in employees:
		existing = frappe.db.exists("Salary Slip", {
			"employee": emp.name, "start_date": from_date, "end_date": to_date, "docstatus": ["!=", 2],
		})
		if existing:
			plan.append({
				"employee": emp.name, "employee_name": emp.employee_name, "company": emp.company,
				"skip_reason": "Salary Slip {0} already exists for this period".format(existing),
			})
			continue
		if emp.name not in ssa_emps:
			plan.append({
				"employee": emp.name, "employee_name": emp.employee_name, "company": emp.company,
				"skip_reason": "No active Salary Structure Assignment",
			})
			continue
		if not att_by_emp.get(emp.name) and not leave_by_emp.get(emp.name):
			plan.append({
				"employee": emp.name, "employee_name": emp.employee_name, "company": emp.company,
				"skip_reason": "No Attendance or Leave data found in this app for this period - likely tracked elsewhere; create this Salary Slip manually",
			})
			continue
		emp_holidays = abs_report._get_employee_holidays_in_range(
			emp.name, emp.company, emp.holiday_list, from_date, to_date, holiday_cache
		)
		days = abs_report.compute_period_days(
			emp_holidays, att_by_emp.get(emp.name, []), leave_by_emp.get(emp.name, []),
			from_date, to_date, total_days,
		)
		# birthday half-day policy (no-op unless the employee has a birthday credit to use)
		from jew_hrms_mobile.birthday_policy import apply_birthday_credit
		days = apply_birthday_credit(days, emp.name, from_date, to_date)
		# Real Attendance/Leave rows exist for this employee, but every single one
		# came back Absent/nothing-paid - possible (resigned-but-still-Active,
		# unrecorded long absence), but unusual enough that a zero-pay Salary Slip
		# should never go out the door unattended. Same "ask HR first" principle as
		# the no-data guard above, just for this narrower case.
		if days["days_paid"] == 0:
			plan.append({
				"employee": emp.name, "employee_name": emp.employee_name, "company": emp.company,
				"skip_reason": "Fully absent for the whole period (0 paid days) - please verify and create manually",
			})
			continue
		plan.append({
			"employee": emp.name, "employee_name": emp.employee_name, "company": emp.company,
			"skip_reason": None, **days,
		})
	return plan


def _create_monthly_salary_slip(abs_report, emp_row, from_date, to_date, days):
	"""Create + submit one real Salary Slip for (employee, from_date..to_date).
	ERPNext's own Salary Slip controller recalculates gross/earned/deduction
	amounts from REAL attendance during insert()/submit() - using its own
	payment-days proration, which (confirmed against this company's real
	historical data - see _simulate_gross_components) does not match how pay
	is actually meant to work here (e.g. it would zero out fixed deductions
	like Professional Tax at low payment-days, and it would prorate Tiffin
	Allowance which should always be paid in full). So: let it insert/submit
	normally first (that's what attaches the correct Salary Structure
	components as real rows), THEN raw-overwrite the resulting amounts and the
	present/absent/leave display fields to the report's own validated formula -
	exactly the same two-step pattern leave_details._sync_salary_slip already
	uses for the display fields alone, just extended to the pay amounts too.
	No GL Entries exist for Salary Slip on this site (verified), so patching
	after submit creates no accounting mismatch. Returns (slip_name, error)."""
	sim = abs_report._simulate_gross_components(emp_row.name, emp_row.company, from_date, to_date)
	if sim is None:
		return None, "No active Salary Structure found for this period"

	slip = frappe.new_doc("Salary Slip")
	slip.employee = emp_row.name
	slip.company = emp_row.company
	slip.posting_date = to_date
	slip.start_date = from_date
	slip.end_date = to_date
	slip.insert(ignore_permissions=True)
	slip.submit()

	working_days = flt(days["working_days"]) or (date_diff(to_date, from_date) + 1)
	days_paid = flt(days["days_paid"])
	cl_pl_days = flt(days["cl_taken"]) + flt(days["pl_taken"])

	detail_rows = frappe.get_all(
		"Salary Detail", filters={"parent": slip.name, "parentfield": "earnings"},
		fields=["name", "salary_component"],
	)
	gross_pay = 0.0
	full_pay = _full_pay_components()
	for d in detail_rows:
		gross_amt = flt(sim["earnings"].get(d.salary_component, 0))
		if d.salary_component in full_pay:
			earned = gross_amt
		else:
			earned = flt(gross_amt * days_paid / working_days) if working_days else 0.0
		frappe.db.set_value("Salary Detail", d.name, "amount", earned, update_modified=False)
		gross_pay += earned

	deduction_rows = frappe.get_all(
		"Salary Detail", filters={"parent": slip.name, "parentfield": "deductions"},
		fields=["name", "salary_component"],
	)
	total_deduction = 0.0
	for d in deduction_rows:
		amt = flt(sim["deductions"].get(d.salary_component, 0))
		frappe.db.set_value("Salary Detail", d.name, "amount", amt, update_modified=False)
		total_deduction += amt

	net_pay = gross_pay - total_deduction
	frappe.db.set_value("Salary Slip", slip.name, {
		"present_days": flt(days["present"]),
		"absent_days": flt(days["absent"]),
		"cl_pl_days": cl_pl_days,
		"leave_without_pay": flt(days["lwp_days"]),
		"total_working_days": working_days,
		"payment_days": days_paid,
		"gross_pay": gross_pay,
		"total_deduction": total_deduction,
		"net_pay": net_pay,
		"rounded_total": round(net_pay),
	}, update_modified=False)
	if _np26_on():
		_np26_add_nhd_to_slip(slip.name, emp_row.name, from_date, to_date, sim, working_days)
	return slip.name, None


@frappe.whitelist()
def preview_monthly_salary_slip_generation(from_date=None, to_date=None):
	"""Dry run for generate_monthly_salary_slips() - read-only, makes no
	database changes. Lets HR sanity-check the plan (who gets a slip, who is
	skipped and why, what their day-counts would be) before the real,
	submitting run happens, whether that's this month's scheduled run or a
	one-off manual call for a past period."""
	_require_admin()
	if _hod_scope() is not None:
		return _fail("You do not have permission.", "permission_denied")   # company-wide salary run: not for an HOD
	from_date = getdate(from_date) if from_date else None
	to_date = getdate(to_date) if to_date else None
	if not from_date or not to_date:
		from_date, to_date = _default_salary_slip_period()
	plan = _plan_monthly_salary_slips(from_date, to_date)
	return _ok({"from_date": str(from_date), "to_date": str(to_date), "plan": plan})


@frappe.whitelist()
def generate_monthly_salary_slips(from_date=None, to_date=None):
	"""Create + submit a Salary Slip for every Active employee (any company)
	with an active Salary Structure Assignment covering the period and no
	Salary Slip already on file for it - the real, writing counterpart to
	preview_monthly_salary_slip_generation(). Safe to re-run: employees who
	already have a slip for the period are skipped, never duplicated. Called
	both by HR (manually, from the admin panel) and by the month-end scheduled
	job (see hooks.py's "cron" entry)."""
	_require_admin()
	if _hod_scope() is not None:
		return _fail("You do not have permission.", "permission_denied")   # company-wide salary run: not for an HOD
	from_date = getdate(from_date) if from_date else None
	to_date = getdate(to_date) if to_date else None
	if not from_date or not to_date:
		from_date, to_date = _default_salary_slip_period()

	abs_report = _abs_report_module()
	plan = _plan_monthly_salary_slips(from_date, to_date)
	created, skipped, failed = [], [], []
	for row in plan:
		if row["skip_reason"]:
			skipped.append({"employee": row["employee"], "employee_name": row["employee_name"], "reason": row["skip_reason"]})
			continue
		emp_row = frappe._dict({"name": row["employee"], "company": row["company"]})
		try:
			slip_name, error = _create_monthly_salary_slip(abs_report, emp_row, from_date, to_date, row)
		except Exception:
			frappe.log_error(title="Monthly Salary Slip auto-generation failed", message=frappe.get_traceback())
			error = "Unexpected error - see Error Log"
			slip_name = None
		if slip_name:
			created.append({"employee": row["employee"], "employee_name": row["employee_name"], "salary_slip": slip_name})
		else:
			failed.append({"employee": row["employee"], "employee_name": row["employee_name"], "reason": error})
	frappe.db.commit()
	summary = {"from_date": str(from_date), "to_date": str(to_date), "created": created, "skipped": skipped, "failed": failed}
	_attendance_logger().info(json.dumps({"stage": "monthly_salary_slip_generation", **summary}, default=str))
	_email_monthly_salary_slip_summary(from_date, to_date, created, skipped, failed)
	return _ok(summary, "Generated {0} Salary Slip(s), skipped {1}, failed {2}.".format(len(created), len(skipped), len(failed)))


def _email_monthly_salary_slip_summary(from_date, to_date, created, skipped, failed):
	"""Best-effort plain summary email to HR after every generation run (scheduled
	or manual) - the two skip categories HR actually needs to act on (no SSA, no
	Attendance/Leave data in this app) are broken out by name, not just counted,
	since those are exactly the employees who now need a Salary Slip made by
	hand this month."""
	recipients = _hr_emails()
	if not recipients:
		return
	no_data = [s for s in skipped if "No Attendance or Leave data" in s["reason"]]
	no_ssa = [s for s in skipped if "No active Salary Structure" in s["reason"]]
	fully_absent = [s for s in skipped if "Fully absent for the whole period" in s["reason"]]
	already_existed = [s for s in skipped if s not in no_data and s not in no_ssa and s not in fully_absent]
	lines = [
		"Monthly Salary Slip auto-generation for {0} to {1}:".format(from_date, to_date),
		"",
		"Created: {0}".format(len(created)),
		"Already existed (skipped): {0}".format(len(already_existed)),
		"No Salary Structure Assignment (skipped): {0}".format(len(no_ssa)),
		"No Attendance/Leave data in this app - please create these manually ({0}):".format(len(no_data)),
	]
	for s in no_data:
		lines.append("  - {0} ({1})".format(s["employee_name"] or s["employee"], s["employee"]))
	if no_ssa:
		lines.append("No Salary Structure Assignment - please set one up ({0}):".format(len(no_ssa)))
		for s in no_ssa:
			lines.append("  - {0} ({1})".format(s["employee_name"] or s["employee"], s["employee"]))
	if fully_absent:
		lines.append("Fully absent the whole period (0 paid days) - please verify ({0}):".format(len(fully_absent)))
		for s in fully_absent:
			lines.append("  - {0} ({1})".format(s["employee_name"] or s["employee"], s["employee"]))
	if failed:
		lines.append("Failed with an error ({0}):".format(len(failed)))
		for f in failed:
			lines.append("  - {0} ({1}): {2}".format(f["employee_name"] or f["employee"], f["employee"], f["reason"]))
	message = "<br>".join(frappe.utils.escape_html(line) for line in lines)
	try:
		frappe.sendmail(recipients=recipients, subject="Monthly Salary Slip generation - {0} to {1}".format(from_date, to_date),
		                message=message, sender=_hrms_sender_email())
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS monthly salary slip summary email failed")


def run_month_end_salary_slip_generation():
	"""Scheduled entry point (see hooks.py) - fires daily at night, but only
	actually generates anything on the LAST day of the month (i.e. when
	tomorrow rolls into a new month), since Frappe's scheduler has no native
	"last day of month" cron trigger."""
	if getdate(add_days(today(), 1)).day != 1:
		return
	try:
		run_sunday_default_present(days_back=35)   # every finished Sunday of the month must have its default Present before slips are built
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS Sunday default Present before month-end failed")
	from_date, to_date = _default_salary_slip_period()
	generate_monthly_salary_slips(from_date=from_date, to_date=to_date)


def send_work_anniversary_hr_notice():
	"""Daily. Replaces HRMS's own Work Anniversary Reminder (switched off in HR
	Settings), which emails EVERY employee of the company - this tells HR only
	who completed a work anniversary today. Scoped to the JEWPL site because
	scheduler hooks run on every site that has this app installed."""
	if frappe.local.site != "jewipl.duxdigitech.in":
		return
	recipients = _hr_emails()
	if not recipients:
		return
	from hrms.controllers.employee_reminders import get_employees_having_an_event_today
	by_company = get_employees_having_an_event_today("work_anniversary")
	rows = []
	for company, persons in (by_company or {}).items():
		for p in persons:
			years = getdate().year - p["date_of_joining"].year
			rows.append("<li><strong>{0}</strong> - {1} ({2} year{3})</li>".format(
				frappe.utils.escape_html(p["name"]), frappe.utils.escape_html(company or ""), years, "" if years == 1 else "s"))
	if not rows:
		return
	message = "<p>Work anniversary today:</p><ul>{0}</ul>".format("".join(rows))
	try:
		frappe.sendmail(recipients=recipients, subject="Work Anniversary Reminder (HR)", message=message, sender=_hrms_sender_email())
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS work anniversary HR notice failed")


# ---------------------------------------------------------------------------
# Statutory deductions (Professional Tax / PF / TDS) set on the Employee record
# itself (see the "Statutory Deductions" section added to the Employee form) -
# kept in sync with the employee's Salary Structure automatically, so HR never
# has to separately go edit the Salary Structure after checking a box here.
# ---------------------------------------------------------------------------

PROFESSIONAL_TAX_FORMULA = "0 if gross_pay <= 18750 else (125 if gross_pay <= 25000 else (167 if gross_pay <= 33333 else (212 if getdate(posting_date).month == 3 else 208)))"


def _employee_current_salary_structure(employee):
	"""(gross_salary, salary_structure_name) from the employee's latest active
	Salary Structure Assignment, or (0, None) if they don't have one yet."""
	ssa = frappe.db.get_value(
		"Salary Structure Assignment", {"employee": employee, "docstatus": 1},
		["salary_structure"], order_by="from_date desc",
	)
	if not ssa:
		return 0.0, None
	earnings = frappe.get_all("Salary Detail", filters={"parent": ssa, "parentfield": "earnings"}, fields=["amount"])
	gross = sum(flt(e.amount) for e in earnings)
	return gross, ssa


# HR Rules Center: PT slabs [[gross from, gross to (None = and above), PT, PT in March], ...]. With the default slabs the
# formula text stays EXACTLY the constant above, so salary structures are not rewritten for nothing.
DEFAULT_PT_SLABS = [[0, 18750, 0, 0], [18751, 25000, 125, 125], [25001, 33333, 167, 167], [33334, None, 208, 212]]


def _pt_slabs():
	s = _hr_rule("pay.pt", DEFAULT_PT_SLABS)
	try:
		s = [[flt(a), (None if b in (None, "") else flt(b)), flt(c), flt(d)] for a, b, c, d in s]
	except Exception:
		return DEFAULT_PT_SLABS
	return s or DEFAULT_PT_SLABS


def _pt_formula():
	slabs = _pt_slabs()
	if [[flt(a), (None if b is None else flt(b)), flt(c), flt(d)] for a, b, c, d in DEFAULT_PT_SLABS] == slabs:
		return PROFESSIONAL_TAX_FORMULA
	expr = None
	for _frm, to, amt, mar in reversed(slabs):
		val = "({0} if getdate(posting_date).month == 3 else {1})".format(mar, amt) if mar != amt else "{0}".format(amt)
		expr = val if (expr is None or to is None) else "({0} if gross_pay <= {1} else {2})".format(val, to, expr)
	return expr or PROFESSIONAL_TAX_FORMULA


def _full_pay_components():
	"""Salary components paid in full regardless of attendance (Rules Center: Payroll → Components paid in full)."""
	v = _hr_rule("pay.full", "Tiffin Allowance")
	names = v if isinstance(v, (list, tuple)) else str(v or "").split(",")
	return {str(x).strip() for x in names if str(x).strip()} or {"Tiffin Allowance"}


def _evaluate_professional_tax(gross_pay):
	from frappe.utils import getdate
	return eval(_pt_formula(), {"getdate": getdate, "gross_pay": flt(gross_pay), "posting_date": today()})


def _sync_salary_structure_deduction(structure_name, component, applicable, amount=None, formula=None):
	"""Add/update/remove ONE deduction row on a (possibly already-submitted)
	Salary Structure to match applicable/amount/formula - the same
	allow_on_submit-based update path already used for the Professional Tax
	slab rollout, generalized to any component."""
	existing_name = frappe.db.get_value(
		"Salary Detail", {"parent": structure_name, "parentfield": "deductions", "salary_component": component}, "name"
	)
	if not applicable:
		if existing_name:
			frappe.delete_doc("Salary Detail", existing_name, ignore_permissions=True, force=True)
		return
	doc = frappe.get_doc("Salary Structure", structure_name)
	row = next((d for d in doc.deductions if d.salary_component == component), None)
	if not row:
		row = doc.append("deductions", {"salary_component": component})
	if formula:
		row.amount_based_on_formula = 1
		row.formula = formula
		row.amount = 0
	else:
		row.amount_based_on_formula = 0
		row.formula = None
		row.amount = flt(amount)
	doc.save(ignore_permissions=True)


def sync_employee_statutory_deductions(doc, method=None):
	"""Employee on_update hook (see hooks.py) - and also called directly from
	the Salary Structure Assignment on_submit hook, for a brand new employee who
	had these boxes checked before any Salary Structure existed yet to sync
	into. Best-effort: a failure here must never block saving the Employee."""
	try:
		gross, structure = _employee_current_salary_structure(doc.name)
		if not structure:
			# No Salary Structure Assignment yet (a brand new employee, most likely) -
			# fall back to their own CTC field so the estimate is still useful right
			# when HR is creating the record, not just after payroll setup later.
			gross = flt(doc.get("ctc"))
		ptax_amount = _evaluate_professional_tax(gross) if doc.get("professional_tax_applicable") else 0
		frappe.db.set_value("Employee", doc.name, "professional_tax_amount", ptax_amount, update_modified=False)

		if not structure:
			return
		_sync_salary_structure_deduction(structure, "Professional Tax", bool(doc.get("professional_tax_applicable")), formula=_pt_formula())
		_sync_salary_structure_deduction(structure, "Provident Fund", bool(doc.get("pf_applicable")), amount=doc.get("pf_amount"))
		_sync_salary_structure_deduction(structure, "TDS", bool(doc.get("tds_applicable")), amount=doc.get("tds_amount"))
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS: sync_employee_statutory_deductions failed")


def sync_statutory_deductions_on_ssa_submit(doc, method=None):
	"""Salary Structure Assignment on_submit hook - a brand new employee may
	have had Professional Tax/PF/TDS checked on their Employee record before
	any Salary Structure existed to sync those into; this catches that case the
	moment their first Salary Structure Assignment is submitted."""
	try:
		employee_doc = frappe.get_doc("Employee", doc.employee)
		sync_employee_statutory_deductions(employee_doc)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS: sync_statutory_deductions_on_ssa_submit failed")


# ---------------------------------------------------------------------------
# On Duty (OD) - self-service on top of ERPNext/HRMS's own standard "Attendance
# Request" doctype (reason="On Duty"), which already knows how to turn an
# approved date range into real Attendance records on submit - no attendance-
# marking logic to reinvent here, only the Pending -> HR decision -> Submit/stay-
# Draft workflow layered on top (see jew_od_status / jew_od_remarks, the two
# custom fields added for this).
# ---------------------------------------------------------------------------

def _od_on_half_leave_ok(employee, from_dt, to_dt, is_full_day, half_part, has_time):
	"""15 Dec 2026 (Rules Center appr.od_half_leave): On Duty may be requested on a day that has an APPROVED HALF-DAY leave, for
	the OTHER half - a half-day duty for the other half, or a "Particular Time" duty. HRMS alone refuses any Attendance Request
	on a leave day ("No attendance records to create"). The leave keeps the day's attendance (Half Day + leave); the duty is
	only recorded and approved, it never turns the leave's Half Day into Present (see _finalize_od_half_present)."""
	try:
		if not cint(_hr_rule("appr.od_half_leave", 1, employee)):
			return False
		if is_full_day and not has_time:
			return False   # a whole-day duty cannot sit on a half-day leave
		has_half = frappe.get_meta("Leave Application").has_field("custom_half_day_type")
		for i in range(date_diff(to_dt, from_dt) + 1):
			d = getdate(add_days(from_dt, i))
			rows = frappe.get_all("Leave Application", filters={"employee": employee, "docstatus": 1, "status": "Approved",
			                                                    "from_date": ["<=", d], "to_date": [">=", d]},
			                      fields=["name", "half_day", "half_day_date", "from_date", "to_date"] + (["custom_half_day_type"] if has_half else []))
			for r in rows:
				half_here = cint(r.half_day) and (getdate(r.half_day_date) == d if r.half_day_date else getdate(r.from_date) == getdate(r.to_date) == d)
				if not half_here:
					return False   # a full leave day: no duty on it
				if half_part and has_half and r.get("custom_half_day_type") and r.custom_half_day_type == half_part:
					return False   # duty asked for the very half that is on leave
		return True
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS OD half-day leave check failed")
		return False


@frappe.whitelist()
def request_on_duty(from_date=None, to_date=None, explanation=None, full_day=1, half_day_date=None, from_time=None, to_time=None, half_day_part=None):
	"""Employee self-service: raise an On Duty request for a date range. Lands as
	a Draft "Attendance Request" (reason=On Duty, jew_od_status=Pending) - nothing
	happens to Attendance until HR approves (decide_on_duty), which submits it and
	lets HRMS's own on_submit create the day(s)' Attendance: every day in the
	range becomes Present, EXCEPT half_day_date (when full_day is unchecked),
	which becomes Half Day instead - see hrms's own Attendance Request logic.
	`time` has no native field on this doctype (On Duty has no time-of-day
	concept in HRMS - only whole-day or one Half Day date) - folded into the
	explanation text purely so HR sees it."""
	employee = _get_current_employee()
	if not from_date or not to_date:
		return _fail("From date and to date are required.", "validation_error")
	if not str(explanation or "").strip():
		return _fail("Please write where / why you are on duty.", "reason_required")
	from_dt, to_dt = getdate(from_date), getdate(to_date)
	if from_dt > to_dt:
		return _fail("From date cannot be after To date.", "validation_error")
	is_full_day = cint(full_day)
	half_day_dt = None
	half_part = ""
	if not is_full_day:
		if not half_day_date:
			return _fail("Half Day date is required when Full Day is unchecked.", "validation_error")
		half_day_dt = getdate(half_day_date)
		if not (from_dt <= half_day_dt <= to_dt):
			return _fail("Half Day date must be within the From/To range.", "validation_error")
		half_part = {"first half": "First Half", "second half": "Second Half"}.get(str(half_day_part or "First Half").strip().lower(), "")
		if not half_part:
			return _fail("Choose which half is On Duty: First Half or Second Half.", "validation_error")
	if frappe.db.exists("Attendance Request", {
		"employee": employee.name, "docstatus": ["<", 2],
		"to_date": [">=", from_dt], "from_date": ["<=", to_dt],
	}):
		return _fail("You already have an On Duty / Work From Home request overlapping these dates.", "duplicate_request")
	_rule_block = _rules_fire("On Duty request", employee.name, lambda: _re().request_context(
		employee.name, "od", from_dt, to_dt, not is_full_day, at_time=from_time))
	if _rule_block:
		return _fail(_rule_block, "blocked_by_rule")
	doc = frappe.new_doc("Attendance Request")
	doc.employee = employee.name
	doc.company = employee.get("company")
	doc.from_date = from_dt
	doc.to_date = to_dt
	doc.reason = "On Duty"
	doc.half_day = 0 if is_full_day else 1
	if half_day_dt:
		doc.half_day_date = half_day_dt
		_set_if_has(doc, "custom_half_day_type", half_part)
	time_note = ""
	if from_time and to_time:
		time_note = " (Time: {0} to {1})".format(from_time, to_time)
	elif from_time or to_time:
		time_note = " (Time: {0})".format(from_time or to_time)
	half_note = "[{0} On Duty, other half in office] ".format(half_part) if half_part else ""
	doc.explanation = "{0}{1}{2}".format(half_note, explanation or "", time_note)
	if from_time and to_time and is_full_day:
		t1, t2 = _parse_od_clock(from_time), _parse_od_clock(to_time)
		if not (t1 and t2 and t1 < t2):
			return _fail("Pick a valid From time and To time (From must be earlier than To).", "validation_error")
	stage_status, _od_recipients = _od_initial_stage(employee)
	doc.jew_od_status = stage_status
	if half_day_dt and from_dt == to_dt and frappe.db.exists("Attendance", {"employee": employee.name, "attendance_date": half_day_dt, "docstatus": 1, "status": "Half Day"}):
		doc.flags.ignore_validate = True    # HRMS refuses a half-day request on a day already marked Half Day; the office half still has to be counted
	elif _od_on_half_leave_ok(employee.name, from_dt, to_dt, is_full_day, half_part, bool(from_time and to_time)) and _od_nothing_to_create(doc):
		# 15 Dec 2026: half-day leave day + duty for the other half - HRMS would refuse ("employee is on leave"); skip only that one check
		doc.validate_no_attendance_to_create = lambda: None
	try:
		doc.insert(ignore_permissions=True)
	except frappe.ValidationError as exc:
		return _fail(str(exc), "validation_error")
	frappe.db.commit()
	_pending_with = "Department Head" if stage_status == "Pending Dept Head" else "approver"
	_safe_insert_notification(employee.name, "On Duty request submitted", f"On Duty from {_fmt_dmy(from_dt)} to {_fmt_dmy(to_dt)} pending {_pending_with} review.", "Info", "Attendance Request", doc.name)
	_send_on_duty_request_email(doc, employee)
	return _ok({"name": doc.name, "whatsapp": _safe_request_whatsapp("on_duty", doc, employee)}, "On Duty request submitted")


def _generate_on_duty_email_action_token(doc, user):
	"""Same single-use, expiring, stage-locked email-action token scheme as the
	Leave / Late-Early email actions (_generate_late_early_email_action_token),
	against Attendance Request's own jew_email_action_token* fields."""
	token = frappe.generate_hash(length=48)
	frappe.db.set_value("Attendance Request", doc.name, {
		"jew_email_action_token": token,
		"jew_email_action_token_user": user or "",
		"jew_email_action_token_stage": doc.jew_od_status,
		"jew_email_action_token_expiry": add_to_date(now_datetime(), days=cint(_hr_rule("appr.link", EMAIL_ACTION_TOKEN_VALIDITY_DAYS))),
	}, update_modified=False)
	return token


def _validate_on_duty_email_action_token(token, action):
	if not token:
		return None, "Invalid or missing action link."
	name = frappe.db.get_value("Attendance Request", {"jew_email_action_token": token}, "name")
	if not name:
		return None, "This link is no longer valid - it may have already been used or superseded."
	doc = frappe.get_doc("Attendance Request", name)
	expiry = doc.get("jew_email_action_token_expiry")
	if expiry and get_datetime(expiry) < now_datetime():
		return None, "This action link has expired."
	if action in ("approve", "reject"):
		if doc.jew_od_status not in ("Pending Dept Head", "Pending"):
			return None, "This request has already been decided."
		stage = doc.get("jew_email_action_token_stage")
		if stage and stage != doc.jew_od_status:
			return None, "This request has already been decided."
	return doc, None


# On Duty from these employees routes to ONE approver (sunil.surana) instead of the
# HR pool, per HR instruction. That approver already has admin/HR rights, so
# decide_on_duty permits their one-click email approval and attendance gets marked.
OD_SPECIAL_APPROVER_EMAIL = "sunil.surana@jewonline.in"
OD_SPECIAL_APPROVER_EMPLOYEES = {"HR-EMP-00732", "HR-EMP-00581", "HR-EMP-00130", "HR-EMP-00592", "HR-EMP-00620"}


def _od_final_approver_emails(employee_doc):
	"""Who gives the FINAL On Duty approval: sunil.surana for the special field
	staff above, otherwise the HR pool."""
	if _sole_approver(employee_doc.name):
		return [_sole_approver(employee_doc.name)]
	if employee_doc.name in OD_SPECIAL_APPROVER_EMPLOYEES:
		return [OD_SPECIAL_APPROVER_EMAIL]
	return _hr_emails()


# NP2/6J rule: every On Duty / Field Duty request of an NP2 or 6J employee is approved by the configured approver(s)
# (site_config "jew_od_approvers", e.g. ["jhabharat985@gmail.com"] = Bharat Jha) in ONE step - no Department Head / HR stage.
def _od_approver_emails():
	return [str(x).lower() for x in (_hr_rule("appr.od_approvers", frappe.conf.get("jew_od_approvers")) or [])] if _np26_on() else []


def _od_is_approver(user=None):
	u = str(user or frappe.session.user).lower()
	em = str(frappe.db.get_value("User", user or frappe.session.user, "email") or u).lower()
	a = _od_approver_emails()
	return u in a or em in a


def _od_np26_employee(employee):
	return bool(_od_approver_emails()) and _np26_is_site_employee(employee)


# An On Duty approver (Bharat Jha) is also Department Head of staff the NP2/6J rule above does not cover: for his own
# team his approval is FINAL too - one step, no HR stage (HR instruction, 05-12-2026). A sole approver still wins.
def _od_final_dept_head(employee):
	"""The Department Head's email when this employee's On Duty is decided finally by that Department Head (because
	he is one of the On Duty approvers), else None. `employee` is an Employee doc/row or an employee id."""
	try:
		if isinstance(employee, str):
			employee = frappe.db.get_value("Employee", employee, ["name", "custom_dept_head_email"], as_dict=True)
		if not employee or _sole_approver(employee.get("name")):
			return None
		dh = _employee_dept_head_email(employee)
		return dh.lower() if dh and dh.lower() in _od_approver_emails() else None
	except Exception:
		return None


def _od_initial_stage(employee_doc):
	"""(status, recipients) for a brand-new On Duty request. The Department Head
	approves first, then it goes to the final approver (HR, or sunil.surana for the
	special field staff). If the employee has no Department Head, or their Department
	Head IS the final approver, the Dept Head stage is skipped so the same person is
	never asked to approve the one request twice."""
	if _od_np26_employee(employee_doc.name):
		return "Pending", _od_approver_emails()
	fdh = _od_final_dept_head(employee_doc)
	if fdh:
		return "Pending", [fdh]
	finals = _od_final_approver_emails(employee_doc) or []
	dh = _employee_dept_head_email(employee_doc)
	if dh and dh.lower() not in [e.lower() for e in finals]:
		return "Pending Dept Head", [dh]
	return "Pending", finals


def _od_stage_recipients(doc, employee_doc):
	"""Approver email(s) for the On Duty request's CURRENT stage."""
	if _od_np26_employee(employee_doc.name):
		return _od_approver_emails()
	fdh = _od_final_dept_head(employee_doc)
	if fdh:
		return [fdh]
	if doc.jew_od_status == "Pending Dept Head":
		dh = _employee_dept_head_email(employee_doc)
		return [dh] if dh else []
	return _od_final_approver_emails(employee_doc)


def _send_on_duty_request_email(doc, employee_doc):
	"""Email HR that an On Duty request is pending, with one-click Approve/Reject/
	View token links (same scheme as the Leave/Late-Early email actions) - opens
	/on_duty_email_action, which posts to confirm_on_duty_email_action."""
	recipients = _od_stage_recipients(doc, employee_doc)
	if not recipients:
		return
	hr_user = recipients[0]
	token = _generate_on_duty_email_action_token(doc, hr_user)
	site = frappe.utils.get_url()
	approve_link = "{0}/on_duty_email_action?token={1}&action=approve".format(site, token)
	reject_link = "{0}/on_duty_email_action?token={1}&action=reject".format(site, token)
	view_link = "{0}/on_duty_email_action?token={1}&action=view".format(site, token)
	date_range = _fmt_dmy(doc.from_date) if doc.from_date == doc.to_date else "{0} to {1}".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date))
	message = """
		<p><strong>{employee}</strong> has requested On Duty from {dates}.</p>
		<p><strong>Reason:</strong> {reason}</p>
		<p style="margin-top:20px;">
			<a href="{approve}" style="background:#1a7f45;color:#fff;padding:11px 22px;border-radius:6px;text-decoration:none;font-weight:600;margin-right:10px;">Approve</a>
			<a href="{reject}" style="background:#b3341f;color:#fff;padding:11px 22px;border-radius:6px;text-decoration:none;font-weight:600;">Reject</a>
		</p>
		<p style="color:#64707a;font-size:12.5px;margin-top:16px;"><a href="{view}">View details</a> - this link works once and expires after {days} days.</p>
	""".format(employee=employee_doc.employee_name or employee_doc.name, dates=date_range, reason=doc.explanation or "-",
	           approve=approve_link, reject=reject_link, view=view_link, days=EMAIL_ACTION_TOKEN_VALIDITY_DAYS)
	try:
		frappe.sendmail(recipients=recipients, subject="On Duty request - {0}".format(employee_doc.employee_name or employee_doc.name),
		                message=message, sender=_hrms_sender_email(), reference_doctype=doc.doctype, reference_name=doc.name)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS on duty request email failed")
	_desk_bell_notify(recipients, doc, "{0}: On Duty requested from {1} - pending your review.".format(employee_doc.employee_name or employee_doc.name, date_range)
	                  + _reason_tail(doc.get("explanation")))
	_notify_approver_employees(recipients, doc, "On Duty approval needed",
	                           _approval_details(doc, employee_doc, "your Department Head approval" if doc.get("jew_od_status") == "Pending Dept Head" else "your approval"))


@frappe.whitelist(allow_guest=True)
def confirm_on_duty_email_action(token=None, action=None, remarks=None, csrf_token=None):
	"""POST target of the on_duty_email_action page (one-click email Approve/
	Reject) - same scheme as confirm_late_early_email_action. Runs as the
	token's intended approver, reusing decide_on_duty. Redirects to a result
	page."""
	from urllib.parse import urlencode
	def _redirect(**params):
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = "/on_duty_email_action?" + urlencode({k: v for k, v in params.items() if v not in (None, "")})
	doc, error = _validate_on_duty_email_action_token(token, action)
	if not doc:
		return _redirect(done=1, ok=0, msg=error or "This link is not valid.")
	if action == "reject" and not (remarks and str(remarks).strip()):
		return _redirect(action="reject", token=token, missing_remarks=1)
	acting_user = doc.get("jew_email_action_token_user") or frappe.session.user
	orig_user = frappe.session.user
	try:
		frappe.set_user(acting_user)
		# Token already authenticated this stage's intended approver (who may be a
		# Department Head without admin rights), so use the internal decider rather
		# than the admin-only whitelisted decide_on_duty.
		if action == "approve":
			res = _decide_on_duty(name=doc.name, action="Approved", remarks=remarks, acting_user=acting_user)
		elif action == "reject":
			res = _decide_on_duty(name=doc.name, action="Rejected", remarks=remarks, acting_user=acting_user)
		else:
			res = {"ok": False, "message": "Unknown action."}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS confirm_on_duty_email_action failed")
		res = {"ok": False, "message": "Could not complete this action."}
	finally:
		frappe.set_user(orig_user)
	ok = bool(res.get("ok"))
	return _redirect(done=1, ok=1 if ok else 0, msg=res.get("message") or ("Done." if ok else "Could not complete this action."))


@frappe.whitelist()
def get_my_on_duty():
	employee = _get_current_employee()
	rows = frappe.get_list(
		"Attendance Request", filters={"employee": employee.name},
		fields=["name", "from_date", "to_date", "explanation", "jew_od_status", "jew_od_remarks", "docstatus", "half_day", "half_day_date", "custom_half_day_type"],
		order_by="from_date desc, modified desc", limit_page_length=100, ignore_permissions=True,
	)
	for r in rows:
		r["pending_with"] = _pending_with_text("Attendance Request", r, employee)
	return _ok({"requests": rows})


@frappe.whitelist()
def get_pending_on_duty():
	_require_login()
	is_adm, is_app = _can_access_admin(), _od_is_approver()
	if not (is_adm or is_app):
		frappe.throw(_("Permission denied"), frappe.PermissionError)
	rows = frappe.get_list(
		"Attendance Request", filters={"jew_od_status": ["in", ["Pending Dept Head", "Pending"]], "docstatus": 0},
		fields=["name", "employee", "employee_name", "from_date", "to_date", "explanation", "half_day", "half_day_date", "custom_half_day_type", "jew_od_status"]
		       + (["jew_day_decision_dh"] if _day_decision_ready("Attendance Request") else []),
		order_by="from_date asc, modified desc", limit_page_length=100, ignore_permissions=True,
	)
	# NP2/6J requests belong to the On Duty approver only; HR/admin keeps everything else
	me = str(frappe.session.user).lower()
	rows = [r for r in rows if (is_app and (_od_np26_employee(r["employee"]) or _od_final_dept_head(r["employee"]) == me))
	        or (is_adm and not _od_np26_employee(r["employee"]))]
	rows = [r for r in rows if _in_hod_scope(r["employee"])]   # HOD with the Admin role: only his own staff
	for r in rows:
		r["employee_name"] = r.get("employee_name") or frappe.db.get_value("Employee", r["employee"], "employee_name")
		r["day_options"] = _day_options_on_duty(r)   # Present / Half Day / Absent / Late / Early (decide_request_day)
		r["dh_day_decision"] = r.get("jew_day_decision_dh")
	return _ok({"requests": rows})


@frappe.whitelist()
def decide_on_duty(name=None, action=None, remarks=None):
	"""App pending-OD screen action (admin/HR). Email one-click actions by a stage
	approver go through _decide_on_duty directly (see confirm_on_duty_email_action)."""
	_require_login()
	req_emp = frappe.db.get_value("Attendance Request", name, "employee") if name else None
	if req_emp and _od_np26_employee(req_emp):
		if not _od_is_approver():
			return _fail("Only the On Duty approver (Bharat Jha) can approve or reject an NP2 / 6J On Duty request.", "permission_denied")
		return _decide_on_duty(name=name, action=action, remarks=remarks, acting_user=frappe.session.user, via_admin=False)
	if req_emp and _od_final_dept_head(req_emp) == str(frappe.session.user).lower():   # his own team: his decision is final
		return _decide_on_duty(name=name, action=action, remarks=remarks, acting_user=frappe.session.user, via_admin=False)
	_require_admin()
	if req_emp and not _in_hod_scope(req_emp):
		return _fail("You do not have permission for this employee.", "permission_denied")
	return _decide_on_duty(name=name, action=action, remarks=remarks, acting_user=frappe.session.user, via_admin=True)


def _od_nothing_to_create(doc):
	"""True when HRMS would refuse this Attendance Request with 'No attendance records to create': every day is a
	holiday, a leave day or already marked with the same status (e.g. Present after a manual / regularized punch)."""
	try:
		warnings = doc.get_attendance_warnings() or []
		days = date_diff(doc.to_date, doc.from_date) + 1
		return len(warnings) == days and not any(w.get("action") == "Overwrite" for w in warnings)
	except Exception:
		return False


def _decide_on_duty(name=None, action=None, remarks=None, acting_user=None, via_admin=False):
	"""Core On Duty decision for the TWO-stage flow: Department Head -> final
	approver (HR, or sunil.surana for the special field staff). Approving at the Dept
	Head stage forwards to the final approver (no attendance yet); approving at the
	final stage submits the Attendance Request so HRMS marks the day(s) Present/Half
	Day. Rejecting at either stage ends it. When via_admin is False (email one-click
	link) acting_user must be the current stage's approver."""
	if not name or not frappe.db.exists("Attendance Request", name):
		return _fail("On Duty request not found.", "not_found")
	if action not in ("Approved", "Rejected"):
		return _fail("A valid action is required.", "validation_error")
	if action == "Rejected" and not remarks:
		return _fail("Remarks are required to reject.", "validation_error")
	doc = frappe.get_doc("Attendance Request", name)
	status = doc.jew_od_status
	if cint(doc.get("half_day")) and doc.get("half_day_date") and getdate(doc.from_date) == getdate(doc.to_date) \
			and frappe.db.exists("Attendance", {"employee": doc.employee, "attendance_date": doc.half_day_date, "docstatus": 1, "status": "Half Day"}):
		doc.flags.ignore_validate = True    # day already marked Half Day: HRMS validation would refuse every save; _finalize_od_half_present counts the office half
	elif _od_nothing_to_create(doc):
		# Every day already has attendance with the same status (or is a holiday / leave): HRMS refuses even SAVING the
		# decision ("No attendance records to create"), so both Approve and Reject failed. Skip only that one check;
		# the attendance already there is left as it is.
		doc.validate_no_attendance_to_create = lambda: None
	if status not in ("Pending Dept Head", "Pending"):
		return _fail("This request has already been decided.", "invalid_status")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	if not via_admin:
		allowed = [e.lower() for e in (_od_stage_recipients(doc, employee_doc) or [])]
		if not acting_user or acting_user.lower() not in allowed:
			return _fail("You are not the approver for this request.", "permission_denied")
	date_range = "{0} to {1}".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date))
	od_final_dh = (not _od_np26_employee(doc.employee)) and bool(_od_final_dept_head(employee_doc))
	if _od_np26_employee(doc.employee) or od_final_dh:
		doc.add_comment("Info", "On Duty {0} by {1}. Remarks: {2}".format(action, _user_display_name(acting_user or frappe.session.user), remarks or "-"))   # approval history
	if action == "Rejected":
		doc.jew_od_status = "Rejected"
		doc.jew_od_remarks = remarks
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		_safe_insert_notification(doc.employee, "On Duty request updated", f"On Duty {date_range}: Rejected", "Info", "Attendance Request", doc.name)
		return _ok({"name": doc.name, "status": "Rejected"}, "On Duty request rejected.")
	if status == "Pending Dept Head" and not _od_np26_employee(doc.employee) and not od_final_dh:   # NP2/6J / OD-approver's own team: one step, final
		# Department Head approved -> forward to the final approver (HR / Sunil).
		doc.jew_od_status = "Pending"
		if remarks:
			doc.jew_od_remarks = remarks
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		try:
			_send_on_duty_request_email(doc, employee_doc)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS OD forward email failed")
		_safe_insert_notification(doc.employee, "On Duty forwarded", f"On Duty {date_range}: Department Head approved; pending final approval.", "Info", "Attendance Request", doc.name)
		return _ok({"name": doc.name, "status": "Pending"}, "Approved by Department Head; forwarded for final approval.")
	doc.jew_od_status = "Approved"
	doc.jew_od_remarks = remarks
	doc.save(ignore_permissions=True)
	try:
		doc.flags.ignore_permissions = True
		doc.submit()
	except Exception as exc:
		frappe.db.rollback()
		return _fail(str(exc)[:200], "submit_failed")
	try:
		if cint(doc.get("half_day")) and doc.get("half_day_date"):
			_finalize_od_half_present(doc.employee, doc.half_day_date)
		elif _od_time_from_text(doc.get("explanation")):
			_apply_time_od_attendance(doc)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS OD half finalize failed")
	frappe.db.commit()
	_safe_insert_notification(doc.employee, "On Duty request updated", f"On Duty {date_range}: Approved", "Info", "Attendance Request", doc.name)
	return _ok({"name": doc.name, "status": "Approved"}, "On Duty request approved.")


def _employee_option(employee):
	description = " · ".join([part for part in [employee.name, employee.department, employee.designation] if part])
	return {
		"value": employee.name,
		"label": employee.employee_name or employee.name,
		"description": description,
	}


@frappe.whitelist()
def get_approvers_overview():
	"""Admin-only: who is currently configured as an approver for Leave Application
	and Late/Early — MD (JEW HRMS Owner role), HR (JEW HRMS HR role), and each
	Department Head (custom_dept_head_email on Employee) with their team. Exists so
	Admin/HR can audit this themselves in the app instead of it only being visible
	via a backend script - a wrong role assignment (e.g. someone holding JEW HRMS
	Owner/HR by mistake) shows up here immediately."""
	_require_admin()
	scope = _hod_scope()   # HOD with the Admin role: only the Department Heads / teams of his own staff

	def _users_for_role(role):
		rows = []
		for u in frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent"):
			if u in ("Administrator", "Guest"):
				continue
			info = frappe.db.get_value("User", u, ["full_name", "email", "enabled"], as_dict=True)
			if info and info.enabled:
				rows.append({"user": u, "name": info.full_name or u, "email": info.email or u})
		return sorted(rows, key=lambda r: r["name"] or "")

	md_users = _users_for_role("JEW HRMS Owner")
	hr_users = _users_for_role("JEW HRMS HR")

	dept_head_rows = frappe.get_all(
		"Employee",
		# NOTE: "not in" with a NULL in the list would poison every row's comparison
		# to NULL/false in SQL, matching nothing - "!=" doesn't have that issue and
		# naturally excludes NULL rows too.
		filters={"status": "Active", "custom_dept_head_email": ["!=", ""]},
		fields=["name", "employee_name", "custom_dept_head_email"],
	)
	if scope is not None:
		dept_head_rows = [e for e in dept_head_rows if e.name in scope]
	grouped = {}
	for e in dept_head_rows:
		grouped.setdefault(e.custom_dept_head_email, []).append({"employee": e.name, "employee_name": e.employee_name or e.name})
	dept_heads = []
	for email, team in grouped.items():
		dept_heads.append({
			"email": email,
			"name": _user_display_name(email) or email,
			"team_count": len(team),
			"team": sorted(team, key=lambda t: t["employee_name"] or ""),
		})
	dept_heads.sort(key=lambda d: d["name"] or "")

	return _ok({"md": md_users, "hr": hr_users, "dept_heads": dept_heads})


@frappe.whitelist()
def get_employee_list(search=None, limit=0, team_only=0):
	_require_login()
	is_admin_access = _can_access_admin()
	is_dept_head = _is_any_dept_head()
	viewer = _attendance_viewer_ids()   # 16 Dec 2026: view-only staff list (site_config jew_attendance_viewers)
	if not (is_admin_access or is_dept_head or viewer):
		return _fail("You do not have permission.", "permission_denied")
	# The mobile app's employee pickers (Assign Location, admin Employee search, ...)
	# fetch this list ONCE with no `search` and then filter client-side as the user
	# types - they never re-call with a `search` term. The old default/cap of
	# 500/1000 silently cut off anyone past that point in employee_name order (664
	# active employees today and growing), so an employee like Roshni Jain simply
	# never existed in the picker's data no matter what was typed - not a
	# permission issue. Admin-only + a rare screen-load call (not per-keystroke),
	# so fetching everyone is cheap; only cap when a caller explicitly asks for less.
	limit = min(int(limit), 5000) if limit else 0
	filters = {"status": "Active"}
	# team_only=1 (the attendance calendar picker): a Department Head sees only their own team even when they also
	# hold the JEW HRMS Admin role; only MD / owner / HR keep the full list.
	restrict_to_team = str(team_only) in ("1", "true", "True") and not _attendance_view_all()
	if not is_admin_access or restrict_to_team:
		# Department head (no admin role): restrict directory to their own team PLUS
		# their own employee record (so they can self face-register / self-assign).
		u = frappe.session.user
		uemail = frappe.db.get_value("User", u, "email") or u
		team = frappe.get_all("Employee", filters={"status": "Active", "custom_dept_head_email": ["in", list({uemail, u})]}, pluck="name")
		if restrict_to_team:
			team = sorted(_attendance_team_names(u))   # attendance calendar: also the teams of the Department Heads under him
		team = sorted(set(team) | viewer)
		own = _get_employee_for_user(u)
		if own and own.name not in team:
			team.append(own.name)
		filters["name"] = ["in", team or ["__none__"]]
	scope = _hod_scope()
	if is_admin_access and not restrict_to_team and scope is not None:
		filters["name"] = ["in", sorted(set(scope) | viewer) or ["__none__"]]   # HOD with the Admin role: only his own staff
	or_filters = None
	if search:
		search_text = f"%{str(search).strip()}%"
		or_filters = [
			["Employee", "name", "like", search_text],
			["Employee", "employee_name", "like", search_text],
			["Employee", "user_id", "like", search_text],
			["Employee", "department", "like", search_text],
			["Employee", "designation", "like", search_text],
		]
	employees = frappe.get_list(
		"Employee",
		filters=filters,
		or_filters=or_filters,
		fields=["name", "employee_name", "department", "designation", "user_id", "custom_project"],
		order_by="employee_name asc",
		limit_page_length=limit or 0,
		ignore_permissions=True,
	)
	project_names = {p.name: p.project_name for p in frappe.get_all("Project", fields=["name", "project_name"])}
	for employee in employees:
		employee.project = project_names.get(employee.custom_project, employee.custom_project or "")
		face = _active_face(employee.name)
		employee.face_registered = bool(face)
		employee.face_last_updated_on = face.last_updated_on if face else None
		employee.location_count = len(_assigned_locations(employee.name))
		employee.value = employee.name
		employee.label = employee.employee_name or employee.name
		employee.description = " · ".join([part for part in [employee.name, employee.designation, employee.project or employee.department] if part])
	return {"ok": True, "success": True, "message": "success", "code": "success", "error": None, "employees": employees, "data": [_employee_option(employee) for employee in employees], "count": len(employees), "roles": list(_roles())}


LATE_EARLY_ACTIVE_STATUSES = ("Pending", "Pending HR", "Approved")


def _late_early_application_count(employee, application_type, date_value=None, exclude=None):
	"""How many SELF-SERVICE Late Coming / Early Going requests (this type only,
	Pending / Pending HR / Approved) the employee has already raised this month —
	deliberately excludes the separate auto-detection engine's rows, since the
	LATE_EARLY_MONTHLY_REQUEST_CAP is about how many times an employee has asked,
	not how many times the system flagged them."""
	start, end = _month_range(date_value)
	filters = {
		"employee": employee,
		"application_type": application_type,
		"application_date": ["between", [start, end]],
		"status": ["in", list(LATE_EARLY_ACTIVE_STATUSES)],
	}
	if exclude:
		filters["name"] = ["!=", exclude]
	return frappe.db.count("JEW Late Early Application", filters)


def _late_early_count(employee, application_type, date_value=None, exclude=None):
	"""Combined monthly usage for Late Coming / Early Going: auto-detected
	JEW Attendance Regularization rows PLUS self-service JEW Late Early Application
	rows (Pending / Pending HR / Approved — an application still counts toward the
	monthly allowance while it's anywhere in the two-stage approval, not just once
	fully Approved) — both systems share ONE monthly allowance, set on
	JEW Shift Attendance Policy.max_late_coming_allowed_per_month / max_early_going_allowed_per_month."""
	count = _issue_count(employee, application_type, date_value)
	if frappe.db.exists("DocType", "JEW Late Early Application"):
		start, end = _month_range(date_value)
		filters = {
			"employee": employee,
			"application_type": application_type,
			"application_date": ["between", [start, end]],
			"status": ["in", list(LATE_EARLY_ACTIVE_STATUSES)],
		}
		if exclude:
			filters["name"] = ["!=", exclude]
		count += frappe.db.count("JEW Late Early Application", filters)
	return count


def _late_early_email_context(doc, employee_doc, decision=None, view=None):
	dh_email = _employee_dept_head_email(employee_doc)
	site = frappe.utils.get_url() + "/jew-hrms/m"
	return {
		"employee_name": employee_doc.employee_name or employee_doc.name,
		"employee_id": employee_doc.name,
		"department": employee_doc.get("department") or "-",
		"application_type": doc.application_type,
		"application_date": _fmt_dmy(doc.application_date),
		"expected_time": doc.expected_time,
		"reason": doc.reason,
		"application_id": doc.name,
		"department_head_name": _user_display_name(dh_email) if dh_email else "-",
		"decision": decision or doc.status,
		"remarks": doc.remarks or "",
		"company_name": employee_doc.get("company") or "Jain Engineering Works (India) Private Limited",
		"app_link": "{0}?view={1}".format(site, view) if view else site,
	}


def _generate_late_early_email_action_token(doc, user):
	"""Issue a single-use, expiring, stage-locked email-action token bound to the
	doc's CURRENT status + the intended approver — same scheme as the Leave
	Application one (_generate_email_action_token), just against this doctype.
	Overwrites any previous token (so an old-stage link can no longer be used)."""
	token = frappe.generate_hash(length=48)
	frappe.db.set_value("JEW Late Early Application", doc.name, {
		"email_action_token": token,
		"email_action_token_user": user or "",
		"email_action_token_stage": doc.status,
		"email_action_token_expiry": add_to_date(now_datetime(), days=cint(_hr_rule("appr.link", EMAIL_ACTION_TOKEN_VALIDITY_DAYS))),
	}, update_modified=False)
	return token


def _validate_late_early_email_action_token(token, action):
	"""Validate a Late/Early email-action token. Returns (doc, None) or (None, error).
	For approve/reject the token must still match the doc's CURRENT status (Pending
	or Pending HR) and the doc must not be finalised; view is lenient."""
	if not token:
		return None, "Invalid or missing action link."
	name = frappe.db.get_value("JEW Late Early Application", {"email_action_token": token}, "name")
	if not name:
		return None, "This link is no longer valid — it may have already been used or superseded."
	doc = frappe.get_doc("JEW Late Early Application", name)
	expiry = doc.get("email_action_token_expiry")
	if expiry and get_datetime(expiry) < now_datetime():
		return None, "This action link has expired."
	if action in ("approve", "reject"):
		if doc.status not in ("Pending", "Pending HR"):
			return None, "This application has already been finalised."
		stage = doc.get("email_action_token_stage")
		if stage and stage != doc.status:
			return None, "This application has already moved to the next stage."
	return doc, None


def _send_late_early_request_email(doc, employee_doc):
	"""Email the employee's Department Head that a Late/Early request is pending
	their approval, with one-click Approve/Reject/View token links (same scheme as
	the Leave Application emails). Best-effort — never breaks the apply call."""
	dh_email = _employee_dept_head_email(employee_doc)
	if not dh_email:
		return
	token = _generate_late_early_email_action_token(doc, dh_email)
	site = frappe.utils.get_url()
	ctx = _late_early_email_context(doc, employee_doc, view="lateEarlyApproval")
	ctx["approve_link"] = "{0}/late_early_email_action?token={1}&action=approve".format(site, token)
	ctx["reject_link"] = "{0}/late_early_email_action?token={1}&action=reject".format(site, token)
	ctx["app_link"] = "{0}/late_early_email_action?token={1}&action=view".format(site, token)
	_send_template_email([dh_email], "Late Early - Dept Head Approval Request", ctx, doc)
	msg = "{0} applied for {1} on {2} - pending your Department Head approval.".format(
		employee_doc.employee_name or employee_doc.name, doc.application_type, _fmt_dmy(doc.application_date))
	_desk_bell_notify([dh_email], doc, msg + _reason_tail(doc.get("reason")))
	_notify_approver_employees([dh_email], doc, "{0} approval needed".format(doc.application_type or "Late / Early"),
	                           _approval_details(doc, employee_doc, "your Department Head approval"))


def _send_late_early_hr_request_email(doc, employee_doc):
	"""Email HR that a Department Head has approved a Late/Early request and it now
	needs HR's sign-off (the second, final approval stage), with one-click
	Approve/Reject/View token links. Best-effort."""
	hr_user = _stage_user_for_role("JEW HRMS HR")
	recipients = _hr_emails()
	if not recipients:
		return
	token = _generate_late_early_email_action_token(doc, hr_user)
	site = frappe.utils.get_url()
	ctx = _late_early_email_context(doc, employee_doc, decision="Pending HR", view="lateEarlyApprovalHr")
	ctx["approve_link"] = "{0}/late_early_email_action?token={1}&action=approve".format(site, token)
	ctx["reject_link"] = "{0}/late_early_email_action?token={1}&action=reject".format(site, token)
	ctx["app_link"] = "{0}/late_early_email_action?token={1}&action=view".format(site, token)
	_send_template_email(recipients, "Late Early - HR Approval Request", ctx, doc)
	msg = "{0} applied for {1} on {2} - pending your HR approval.".format(
		employee_doc.employee_name or employee_doc.name, doc.application_type, _fmt_dmy(doc.application_date))
	_desk_bell_notify(recipients, doc, msg + _reason_tail(doc.get("reason")))
	_notify_approver_employees(recipients, doc, "{0} approval needed".format(doc.application_type or "Late / Early"),
	                           _approval_details(doc, employee_doc, "your HR approval (Department Head approved)"))


def _send_late_early_decision_email(doc, employee_doc, decision):
	"""Email the employee once the application is FINALLY decided (HR-approved or
	rejected at either stage). Best-effort. The link opens the app straight to the
	employee's own Late/Early requests list."""
	appl = _applicant_email(employee_doc)
	if not appl:
		return
	ctx = _late_early_email_context(doc, employee_doc, decision=decision, view="lateEarly")
	_send_template_email([appl], "Late Early - Employee Notified After Decision", ctx, doc)


def _send_late_early_applied_email(doc, employee_doc):
	"""Confirmation e-mail to the APPLICANT the moment a Late Coming / Early Going request is submitted
	(until now only the Department Head was mailed, so the employee heard nothing). Information only - no
	action links. If the employee has no Department Head configured, say so, because then the request has
	not reached any approver. Best-effort: never breaks the application insert."""
	try:
		applicant = _applicant_email(employee_doc)
		if not applicant:
			return
		dh_email = _employee_dept_head_email(employee_doc)
		try:
			hh, mm = str(doc.expected_time).split(":")[:2]
			time_label = "{0:02d}:{1:02d}".format(int(hh), int(mm))
		except Exception:
			time_label = str(doc.expected_time or "-")
		emp_name = employee_doc.employee_name or employee_doc.name
		if dh_email:
			status_line = (
				"It has been sent to your Department Head (<strong>{0}</strong>) for approval, and then to HR. "
				"You will get another email once it is decided."
			).format(frappe.utils.escape_html(dh_email))
		else:
			status_line = (
				"<strong>No Department Head is set for you, so this request has NOT reached an approver.</strong> "
				"Please contact HR."
			)
		message = (
			"<p>Hello {emp},</p>"
			"<p>Your <strong>{kind}</strong> request for <strong>{day}</strong> (expected time <strong>{tm}</strong>) "
			"has been submitted.</p><p><strong>Reason:</strong> {reason}</p><p>{status}</p>"
			"<p style=\"color:#64707a;font-size:12.5px;margin-top:14px;\">This is an information-only message.</p>"
		).format(
			emp=frappe.utils.escape_html(emp_name), kind=frappe.utils.escape_html(doc.application_type or "-"),
			day=_fmt_dmy(doc.application_date), tm=time_label,
			reason=frappe.utils.escape_html(doc.get("reason") or "-"), status=status_line,
		)
		frappe.sendmail(
			recipients=[applicant],
			subject="{0} request submitted ({1})".format(doc.application_type, _fmt_dmy(doc.application_date)),
			message=message,
			sender=_hrms_sender_email(),
			reference_doctype=doc.doctype,
			reference_name=doc.name,
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS late/early applicant confirmation failed")


@frappe.whitelist()
def apply_late_early(application_type=None, application_date=None, expected_time=None, reason=None):
	employee = _get_current_employee()
	if application_type not in ("Late Coming", "Early Going"):
		return _fail("Application type must be Late Coming or Early Going.", "validation_error")
	if not application_date or not expected_time or not reason:
		return _fail("Application date, expected time and reason are required.", "validation_error")
	application_date = getdate(application_date)
	if application_date < getdate(today()):
		return _fail("Application Date cannot be in the past.", "past_date_not_allowed")
	policy = _get_active_policy(employee=employee.name, shift=employee.get("default_shift"))
	if not policy:
		return _fail("Shift policy is not configured. Please contact HR/Admin.", "shift_policy_missing")
	# Hard cap: at most LATE_EARLY_MONTHLY_REQUEST_CAP self-service requests of THIS
	# type per month — reject the request outright rather than letting it go to the
	# Department Head. (Separately, LATE_EARLY_HALF_DAY_THRESHOLD still applies at
	# decision time against the combined auto-detected + self-service count.)
	request_cap = cint(_hr_rule("late.req_cap", LATE_EARLY_MONTHLY_REQUEST_CAP, employee.name))
	existing_count = _late_early_application_count(employee.name, application_type, application_date)
	if existing_count >= request_cap:
		return _fail(
			"You have already used {0} {1} requests this month.".format(request_cap, application_type),
			"monthly_cap_exceeded",
		)
	if frappe.db.exists("JEW Late Early Application", {
		"employee": employee.name,
		"application_date": application_date,
		"application_type": application_type,
		"status": ["in", list(LATE_EARLY_ACTIVE_STATUSES)],
	}):
		return _fail("You already have a {0} application for this date.".format(application_type), "duplicate_application")
	_rule_block = _rules_fire("Late / early request", employee.name, lambda: _re().request_context(
		employee.name, "late_early", application_date, at_time=expected_time))
	if _rule_block:
		return _fail(_rule_block, "blocked_by_rule")
	doc = frappe.get_doc({
		"doctype": "JEW Late Early Application",
		"employee": employee.name,
		"application_type": application_type,
		"application_date": application_date,
		"expected_time": expected_time,
		"shift_name": policy.shift_name,
		"reason": reason,
		"status": "Pending",
	})
	doc.insert(ignore_permissions=True)
	frappe.db.commit()
	_safe_insert_notification(employee.name, "Late/Early application submitted", f"{application_type} on {application_date} pending your Department Head's review.", "Info", "JEW Late Early Application", doc.name)
	_send_late_early_request_email(doc, employee)
	_send_late_early_applied_email(doc, employee)
	return _ok({"name": doc.name, "whatsapp": _safe_request_whatsapp("late_early", doc, employee)}, "Application submitted")


@frappe.whitelist()
def get_my_late_early(month=None):
	employee = _get_current_employee()
	fields = ["name", "application_type", "application_date", "expected_time", "reason", "status", "remarks"]
	if frappe.get_meta("JEW Late Early Application").has_field("jew_cancel_status"):
		fields.extend(["jew_cancel_status", "jew_cancel_remarks"])
	rows = frappe.get_list(
		"JEW Late Early Application",
		filters={"employee": employee.name},
		fields=fields,
		order_by="application_date desc, modified desc",
		limit_page_length=100,
		ignore_permissions=True,
	)
	for r in rows:
		r["pending_with"] = _pending_with_text("JEW Late Early Application", r, employee)
	# his shift's start / end: the app fills the expected time with it (Late Coming -> start, Early Going -> end)
	shift = None
	try:
		pol = _get_active_policy(employee=employee.name, shift=employee.get("default_shift"))
		if pol and pol.get("shift_start_time") and pol.get("shift_end_time"):
			hm = lambda t: str(t or "")[:8].rjust(8, "0")[:5]
			shift = {"name": pol.get("shift_name") or "", "start": hm(pol.shift_start_time), "end": hm(pol.shift_end_time)}
	except Exception:
		shift = None
	return _ok({"applications": rows, "shift": shift})


def _send_late_early_cancelled_email(doc, employee_doc, prior_status, reason, auto_time=None):
	"""A Late Coming / Early Going request was cancelled - by the employee, or (auto_time given, 'HH:MM') automatically
	because the employee turned out to be on time (checked in on time / checked out on time). If it had already been
	approved at some level (status was 'Pending HR' or 'Approved'), mail those approvers - the Department Head and
	HR - what happened, including the reason. A request that was still 'Pending' (nobody approved yet) only gets a
	Desk bell for the Department Head - no mail. Best-effort: never breaks the cancel itself."""
	try:
		emp_name = employee_doc.get("employee_name") or employee_doc.name
		day = _fmt_dmy(doc.application_date)
		is_late = doc.application_type == "Late Coming"
		dh = doc.get("dept_head_approved_by") or _employee_dept_head_email(employee_doc)
		if auto_time:
			came = "came to the office on time (checked in at {0})".format(auto_time) if is_late else "left on time (checked out at {0})".format(auto_time)
		if prior_status == "Pending":
			if dh:
				if auto_time:
					msg = "{0} {1}, so their {2} request for {3} (pending your approval) was cancelled automatically.".format(emp_name, came, doc.application_type, day)
				else:
					msg = "{0} cancelled their {1} request for {2} (it was pending your approval) - reason: {3}".format(emp_name, doc.application_type, day, reason or "-")
				_desk_bell_notify([dh], doc, msg)
			return
		recipients = []
		for r in [dh] + list(_hr_emails() or []):
			if r and "@" in r and r not in recipients:
				recipients.append(r)
		if not recipients:
			return
		try:
			hh, mm = str(doc.expected_time).split(":")[:2]
			time_label = "{0:02d}:{1:02d}".format(int(hh), int(mm))
		except Exception:
			time_label = str(doc.expected_time or "-")
		if prior_status == "Approved":
			was = "It had been approved by the Department Head and HR."
		else:
			was = "It had been approved by the Department Head and was waiting for HR approval."
		esc = frappe.utils.escape_html
		if auto_time:
			lead = (
				"<p><strong>{emp}</strong> ({eid}) {came}, so their <strong>{kind}</strong> request "
				"for <strong>{day}</strong> (expected time <strong>{tm}</strong>) was <strong>cancelled automatically</strong>.</p>"
			).format(emp=esc(emp_name), eid=esc(employee_doc.name), came=came, kind=esc(doc.application_type or "-"), day=day, tm=time_label)
			why_line = ""
			subject = "{0} request auto-cancelled ({1}) - {2} ({3})".format(doc.application_type, "came on time" if is_late else "left on time", emp_name, day)
			bell = "{0} {1} - {2} request for {3} was cancelled automatically.".format(emp_name, came, doc.application_type, day)
		else:
			lead = (
				"<p><strong>{emp}</strong> ({eid}) has <strong>cancelled</strong> their <strong>{kind}</strong> request "
				"for <strong>{day}</strong> (expected time <strong>{tm}</strong>).</p>"
			).format(emp=esc(emp_name), eid=esc(employee_doc.name), kind=esc(doc.application_type or "-"), day=day, tm=time_label)
			why_line = "<p><strong>Reason for cancellation:</strong> {0}</p>".format(esc(reason or "-"))
			subject = "{0} request cancelled - {1} ({2})".format(doc.application_type, emp_name, day)
			bell = "{0} cancelled their {1} request for {2} - reason: {3}".format(emp_name, doc.application_type, day, reason or "-")
		message = (
			"<p>Hello,</p>" + lead +
			"<p>{was}</p><p><strong>Original reason:</strong> {orig}</p>".format(was=was, orig=esc(doc.get("reason") or "-")) + why_line +
			"<p>No further action is needed - the request is cancelled and no longer counts toward the monthly Late Coming / Early Going limit.</p>"
			"<p style=\"color:#64707a;font-size:12.5px;margin-top:14px;\">This is an information-only message.</p>"
		)
		frappe.sendmail(
			recipients=recipients, subject=subject, message=message, sender=_hrms_sender_email(),
			reference_doctype=doc.doctype, reference_name=doc.name,
		)
		_desk_bell_notify(recipients, doc, bell)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS late/early cancelled notification failed")


def _auto_cancel_unneeded_late_early(employee_doc, application_type, in_time=None, out_time=None):
	"""Late Coming (checked after Mark IN) / Early Going (checked after Mark OUT): if the employee has such a request
	for that day (Pending / Pending HR / Approved) but actually turned out to be ON TIME - the attendance policy does
	not flag that punch as a Late Coming / Early Going (shift start + late grace, shift end - early grace, incl. On
	Duty and festival adjustments) - the request is not needed: cancel it automatically (frees the monthly limit),
	tell the employee in the app, and tell the approvers exactly as for a manual cancellation (mail to whoever
	approved it: Department Head + HR; a still-Pending request only gets the Department Head a bell).
	Returns the names cancelled. Best-effort, the caller wraps it."""
	is_late = application_type == "Late Coming"
	punch = get_datetime(in_time if is_late else out_time)
	if not punch:
		return []
	day = punch.date()
	names = frappe.get_all(
		"JEW Late Early Application",
		filters={"employee": employee_doc.name, "application_type": application_type, "application_date": day,
			"status": ["in", ["Pending", "Pending HR", "Approved"]]},
		pluck="name",
	)
	if not names:
		return []
	result = _evaluate_attendance_policy(
		employee_doc.name, day, get_datetime(in_time) if in_time else None, get_datetime(out_time) if out_time else None,
		employee_doc.get("default_shift"))
	if result.get("ok") is False:
		return []  # no policy configured - cannot judge, leave the request alone
	if any(i.get("issue_type") == application_type for i in (result.get("issues") or [])):
		return []  # genuinely late / early: the request is still needed
	# The Late Coming / Early Going FLAG grace (e.g. 90 / 60 min) is far wider than the real office timing. For the auto-cancel the
	# employee is "on time" only if the punch is inside the strict window: IN within the login grace of shift start, OUT within the
	# logout grace of shift end (e.g. 18:30 shift, 15 min grace -> OUT must be 18:15 or later). Leaving at 17:36 is an early going.
	try:
		pol = _get_active_policy(employee=employee_doc.name, shift=employee_doc.get("default_shift"))
		if pol:
			st, en = _parse_time(pol.shift_start_time, None), _parse_time(pol.shift_end_time, None)
			if st and en and en <= st and en.hour < 12:
				en = en.replace(hour=en.hour + 12)   # end typed as 5:00 for a 17:00 finish (e.g. General shift)
			if st and en and en > st:
				strict = (datetime.combine(day, st) + timedelta(minutes=int(pol.get("attendance_login_grace_minute") or 0))) if is_late 					else (datetime.combine(day, en) - timedelta(minutes=int(pol.get("attendance_logout_grace_minute") or 0)))
				if (is_late and punch > strict) or ((not is_late) and punch < strict):
					return []
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS late/early auto-cancel strict window check failed")
	at = punch.strftime("%H:%M")
	cancelled = []
	for name in names:
		doc = frappe.get_doc("JEW Late Early Application", name)
		prior = doc.status
		doc.status = "Cancelled"
		doc.jew_cancel_reason = ("Auto-cancelled: employee checked in on time at {0}." if is_late else "Auto-cancelled: employee checked out on time at {0}.").format(at)
		doc.jew_cancel_requested_on = now_datetime()
		doc.save(ignore_permissions=True)
		cancelled.append(name)
		_safe_insert_notification(
			employee_doc.name, "{0} request cancelled automatically".format(application_type),
			("You checked in on time at {0}, so your Late Coming request for {1} was cancelled automatically." if is_late
				else "You checked out on time at {0}, so your Early Going request for {1} was cancelled automatically.").format(at, _fmt_dmy(day)),
			"Info", "JEW Late Early Application", doc.name)
		_send_late_early_cancelled_email(doc, employee_doc, prior, doc.jew_cancel_reason, auto_time=at)
	frappe.db.commit()
	return cancelled


def _auto_cancel_unneeded_late_coming(employee_doc, in_time):
	return _auto_cancel_unneeded_late_early(employee_doc, "Late Coming", in_time=in_time)


@frappe.whitelist()
def cancel_late_early(name=None, reason=None):
	"""The employee cancels their own Late Coming / Early Going request, effective immediately (no HR step):
	  - 'Pending' (nobody approved yet)       -> cancelled; reason REQUIRED (shown to the Department Head
	    in his Desk bell, no e-mail);
	  - 'Pending HR' / 'Approved' (approved at some level) -> cancelled; reason REQUIRED and e-mailed to the
	    approvers (Department Head + HR). An Approved request for a PAST date still has to go through the HR
	    'Request cancel' flow (request_late_early_cancellation) - cancelling it directly would only free the
	    monthly limit after the fact."""
	employee = _get_current_employee()
	if not name or not frappe.db.exists("JEW Late Early Application", name):
		return _fail("Application not found.", "not_found")
	doc = frappe.get_doc("JEW Late Early Application", name)
	if doc.employee != employee.name and not _is_admin():
		return _fail("You do not have permission.", "permission_denied")
	prior = doc.status
	if prior not in ("Pending", "Pending HR", "Approved"):
		return _fail("This application can no longer be cancelled.", "invalid_status")
	if doc.get("jew_cancel_status") == CANCEL_REQUEST_STATUSES["pending_hr"]:
		return _fail("A cancellation request is already pending with HR for this application.", "already_pending")
	reason = (reason or "").strip()
	if not reason:
		return _fail("Please enter a reason for the cancellation.", "validation_error")
	if prior == "Approved" and getdate(doc.application_date) < getdate(today()):
		return _fail("This approved request is for a past date - please use 'Request cancel' so HR can approve the cancellation.", "invalid_status")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	doc.status = "Cancelled"
	if reason:
		doc.jew_cancel_reason = reason
	doc.jew_cancel_requested_on = now_datetime()
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	_send_late_early_cancelled_email(doc, employee_doc, prior, reason)
	return _ok({"whatsapp": _safe_request_whatsapp("late_early_cancelled", doc)}, "Application cancelled")


def _dept_head_team(user=None):
	"""Active employee names whose configured Department Head is `user`."""
	u = user or frappe.session.user
	uemail = frappe.db.get_value("User", u, "email") or u
	return frappe.get_all("Employee", filters={"status": "Active", "custom_dept_head_email": ["in", list({uemail, u})]}, pluck="name")


def _enrich_late_early_rows(rows):
	for r in rows:
		r.update(_approval_context(r.get("employee"), r.get("application_date")))
		try:
			r["ctx_month_late_early"] = _late_early_combined_count(r.get("employee"), r.get("application_date"), r.get("name"))
		except Exception:
			pass


@frappe.whitelist()
def get_pending_late_early():
	"""Late/Early approval is STRICT Department Head only — each dept head sees only
	their own team's pending requests, not a general HR/Admin view."""
	_require_login()
	if not _is_any_dept_head():
		return _fail("You do not have permission.", "permission_denied")
	team = _dept_head_team()
	if not team:
		return _ok({"applications": []})
	rows = frappe.get_list(
		"JEW Late Early Application",
		filters={"status": "Pending", "employee": ["in", team]},
		fields=["name", "employee", "employee_name", "application_type", "application_date", "expected_time", "shift_name", "reason", "status", "creation"],
		order_by="application_date asc, modified desc",
		limit_page_length=100,
		ignore_permissions=True,
	)
	_enrich_late_early_rows(rows)
	ready = _day_decision_ready("JEW Late Early Application")
	for r in rows:
		r["day_options"] = ready   # the Department Head may mark the day (decide_request_day)
	return _ok({"applications": rows})


@frappe.whitelist()
def get_pending_late_early_hr():
	"""Second, final approval stage: once the employee's Department Head has
	approved, the application moves to 'Pending HR' and only HR (JEW HRMS HR) can
	see/decide it here — this is a company-wide queue, not scoped to any one team,
	since HR is the single final sign-off for every Late/Early request."""
	_require_login()
	if not _is_workflow_hr():
		return _fail("You do not have permission.", "permission_denied")
	rows = frappe.get_list(
		"JEW Late Early Application",
		filters={"status": "Pending HR"},
		fields=["name", "employee", "employee_name", "application_type", "application_date", "expected_time", "shift_name", "reason", "status", "dept_head_approved_by", "dept_head_approved_on", "creation"]
		       + (["jew_day_decision_dh"] if _day_decision_ready("JEW Late Early Application") else []),
		order_by="application_date asc, modified desc",
		limit_page_length=100,
		ignore_permissions=True,
	)
	_enrich_late_early_rows(rows)
	ready = _day_decision_ready("JEW Late Early Application")
	for r in rows:
		# HR gets the day choices only where Rules Center "appr.day_decision_hr" is on (Indore Office)
		r["day_options"] = ready and _day_decision_to_hr(r.get("employee")) and not _sole_approver(r.get("employee"), r.get("name"))
		r["dh_day_decision"] = r.get("jew_day_decision_dh")
	return _ok({"applications": rows})


def _late_early_combined_count(employee, date_value=None, exclude=None):
	"""Combined Late Coming + Early Going usage for the month (both count toward
	the same LATE_EARLY_HALF_DAY_THRESHOLD, per 'X Early Going or Late Coming')."""
	return (
		_late_early_count(employee, "Late Coming", date_value, exclude)
		+ _late_early_count(employee, "Early Going", date_value, exclude)
	)


def _mark_half_day_for_late_early(employee, attendance_date):
	"""Best-effort: mark `attendance_date` as Half Day once the monthly Late/Early
	threshold is crossed. Never raises — an Attendance-marking failure must not
	block the approval itself."""
	try:
		attendance_date = getdate(attendance_date)
		existing = frappe.db.get_value(
			"Attendance", {"employee": employee, "attendance_date": attendance_date, "docstatus": ["<", 2]}, "name"
		)
		if existing:
			frappe.db.set_value("Attendance", existing, "status", "Half Day", update_modified=False)
			return
		emp = frappe.db.get_value("Employee", employee, ["company", "status"], as_dict=True) or frappe._dict()
		if emp.get("status") and emp.status != "Active":
			return
		doc = frappe.new_doc("Attendance")
		doc.employee = employee
		if emp.get("company"):
			doc.company = emp.company
		doc.attendance_date = attendance_date
		doc.status = "Half Day"
		doc.insert(ignore_permissions=True)
		doc.submit()
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS late/early half-day mark failed")


@frappe.whitelist()
def decide_late_early(name=None, decision=None, remarks=None):
	"""Two-stage approval: Department Head decides first (Pending -> Pending HR /
	Rejected), then HR gives the final sign-off (Pending HR -> Approved / Rejected).
	Which stage a caller may act on is determined by the application's CURRENT
	status, not by who they are — so this one endpoint serves both the Dept Head's
	and HR's decide actions; the app just points each screen at it."""
	_require_login()
	if not name or decision not in ("Approved", "Rejected"):
		return _fail("Application and a valid decision are required.", "validation_error")
	doc = frappe.get_doc("JEW Late Early Application", name)
	employee_doc = frappe.get_doc("Employee", doc.employee)

	if doc.status == "Pending":
		if not _is_dept_head_of(frappe.session.user, employee_doc) and not _is_sole_approver_user(doc.employee, name=doc.name):
			return _fail("You do not have permission.", "permission_denied")
		if decision == "Rejected" and not remarks:
			return _fail("Reject Reason required.", "reject_reason_required")
		doc.dept_head_approved_by = frappe.session.user
		doc.dept_head_approved_on = get_datetime(now_datetime())
		doc.reviewed_by = frappe.session.user
		doc.reviewed_on = doc.dept_head_approved_on
		doc.remarks = remarks
		if decision == "Approved" and _sole_approver(doc.employee, doc.name):
			# sole approver's approval is final: run the final (HR-stage) block below with his decision
			doc.status = "Pending HR"
			doc.save(ignore_permissions=True)
			return decide_late_early(name=name, decision=decision, remarks=remarks)
		if decision == "Approved":
			doc.status = "Pending HR"
			doc.save(ignore_permissions=True)
			_safe_insert_notification(doc.employee, "Late/Early application updated", f"{doc.application_type} on {doc.application_date}: approved by Department Head, pending HR.", "Info", "JEW Late Early Application", doc.name)
			_send_late_early_hr_request_email(doc, employee_doc)
			frappe.db.commit()
			return _ok({"name": doc.name, "status": doc.status}, "Sent to HR for final approval")
		doc.status = "Rejected"
		doc.save(ignore_permissions=True)
		_safe_insert_notification(doc.employee, "Late/Early application updated", f"{doc.application_type} on {doc.application_date}: Rejected", "Info", "JEW Late Early Application", doc.name)
		_send_late_early_decision_email(doc, employee_doc, "Rejected")
		frappe.db.commit()
		return _ok({"name": doc.name, "status": doc.status}, "Application updated")

	if doc.status == "Pending HR":
		if not (_is_workflow_hr() and not _sole_approver(doc.employee, doc.name)) and not _is_sole_approver_user(doc.employee, name=doc.name):
			return _fail("You do not have permission.", "permission_denied")
		if decision == "Rejected" and not remarks:
			return _fail("Reject Reason required.", "reject_reason_required")
		doc.hr_approved_by = frappe.session.user
		doc.hr_approved_on = get_datetime(now_datetime())
		doc.reviewed_by = frappe.session.user
		doc.reviewed_on = doc.hr_approved_on
		doc.remarks = remarks
		doc.status = decision
		doc.save(ignore_permissions=True)
		if decision == "Approved" and _late_early_combined_count(doc.employee, doc.application_date) >= cint(_hr_rule("late.combined", LATE_EARLY_HALF_DAY_THRESHOLD, doc.employee)):
			_mark_half_day_for_late_early(doc.employee, doc.application_date)
		_safe_insert_notification(doc.employee, "Late/Early application updated", f"{doc.application_type} on {doc.application_date}: {decision}", "Info", "JEW Late Early Application", doc.name)
		_send_late_early_decision_email(doc, employee_doc, decision)
		frappe.db.commit()
		return _ok({"name": doc.name, "status": doc.status}, "Application updated")

	return _fail("This application has already been decided.", "invalid_status")


# ---- Dept Head marks the day (10 Dec 2026) --------------------------------------------------------------------------------
# Besides Approve / Reject, the Department Head (or a sole / On Duty approver) can decide a Leave, Late Coming / Early Going or
# On Duty request by marking the day(s) Present, Half Day, Absent, Late Coming or Early Going - the same choices as
# Regularization. That choice is final, except where HR Rules Center "appr.day_decision_hr" is on (Indore Office): there it goes
# to HR only (never MD), and HR decides with the same choices. A leave decided this way is closed as not granted (no leave is
# deducted); a Late / Early or On Duty request is Approved (Rejected when Absent). Days up to today are marked at once, later
# days by the nightly job the night after each day (apply_due_day_decisions). Email one-click links stay Approve / Reject.
DAY_DECISIONS = {"Present": ("Present", 0, 0), "Half Day": ("Half Day", 0, 0), "Absent": ("Absent", 0, 0),
                 "Late Coming": ("Present", 1, 0), "Early Going": ("Present", 0, 1)}
DAY_DECISION_KINDS = {"leave": "Leave Application", "late_early": "JEW Late Early Application", "on_duty": "Attendance Request"}


def ensure_day_decision_fields():
	"""One-time / idempotent: the three fields that hold the day decision on each request doctype."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
	opts = "\n" + "\n".join(DAY_DECISIONS)
	after = {"Leave Application": "jew_hrms_approval_status", "JEW Late Early Application": "remarks", "Attendance Request": "jew_od_remarks"}
	create_custom_fields({dt: [
		{"fieldname": "jew_day_decision", "label": "Day marked as", "fieldtype": "Select", "options": opts, "read_only": 1, "no_copy": 1, "insert_after": after[dt]},
		{"fieldname": "jew_day_decision_dh", "label": "Dept Head chose", "fieldtype": "Select", "options": opts, "read_only": 1, "no_copy": 1, "insert_after": "jew_day_decision"},
		{"fieldname": "jew_day_decision_on", "label": "Day decided on", "fieldtype": "Datetime", "read_only": 1, "no_copy": 1, "insert_after": "jew_day_decision_dh"},
	] for dt in after}, update=True)


def _day_decision_ready(doctype):
	try:
		return frappe.db.has_column(doctype, "jew_day_decision")
	except Exception:
		return False


def _day_decision_to_hr(employee):
	"""HR Rules Center "appr.day_decision_hr" (on for the Indore Office project): the Dept Head's choice goes to HR."""
	return bool(cint(_hr_rule("appr.day_decision_hr", 0, employee)))


def _day_reason(decision, stage, remarks=None):
	return "Marked {0} by {1}.".format(decision, stage) + (" " + remarks.strip() if remarks and remarks.strip() else "")


def _holiday_dates(employee, from_date, to_date):
	try:
		from erpnext.setup.doctype.employee.employee import get_holiday_list_for_employee
		hl = get_holiday_list_for_employee(employee, raise_exception=False)
	except Exception:
		hl = None
	if not hl:
		return set()
	return {getdate(d) for d in frappe.get_all("Holiday", filters={"parent": hl, "holiday_date": ["between", [from_date, to_date]]}, pluck="holiday_date")}


def _mark_decided_day(employee, day, decision, note):
	"""Set one day's Attendance to the decided status (create + submit it when there is none). A day that is On Leave
	through another approved leave is left alone. Never raises."""
	status, late, early = DAY_DECISIONS[decision]
	try:
		meta = frappe.get_meta("Attendance")
		att = frappe.db.get_value("Attendance", {"employee": employee, "attendance_date": getdate(day), "docstatus": ["<", 2]}, ["name", "status"], as_dict=True)
		if att:
			if att.status == "On Leave":
				return None
			upd = {"status": status}
			if meta.has_field("late_entry"):
				upd["late_entry"] = late
			if meta.has_field("early_exit"):
				upd["early_exit"] = early
			if status != "Half Day" and meta.has_field("half_day_status"):
				upd["half_day_status"] = None
			frappe.db.set_value("Attendance", att.name, upd)
			name = att.name
		else:
			emp = frappe.db.get_value("Employee", employee, ["company", "status"], as_dict=True) or frappe._dict()
			if emp.get("status") and emp.status != "Active":
				return None
			doc = frappe.new_doc("Attendance")
			doc.employee, doc.attendance_date, doc.status = employee, getdate(day), status
			if emp.get("company"):
				doc.company = emp.company
			if late and meta.has_field("late_entry"):
				doc.late_entry = 1
			if early and meta.has_field("early_exit"):
				doc.early_exit = 1
			doc.insert(ignore_permissions=True)
			doc.submit()
			name = doc.name
		frappe.get_doc("Attendance", name).add_comment("Info", note)
		return name
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS day decision -> attendance failed")
		return None


def _apply_day_decision(employee, from_date, to_date, decision, note):
	"""Mark every working day of the request up to today; later days are marked by apply_due_day_decisions."""
	start, end = getdate(from_date), min(getdate(to_date or from_date), getdate(today()))
	if start > end:
		return []
	hol = _holiday_dates(employee, start, end)
	done, d = [], start
	while d <= end:
		if d not in hol and _mark_decided_day(employee, d, decision, note):
			done.append(str(d))
		d = getdate(add_days(d, 1))
	return done


def apply_due_day_decisions(day=None):
	"""Nightly (process_missing_attendance): a day that was still ahead when its request was decided is marked the night after."""
	day = getdate(day or add_days(today(), -1))
	day_start = datetime.combine(day, time.min)
	done = 0
	for doctype, f_from, f_to in (("Leave Application", "from_date", "to_date"), ("Attendance Request", "from_date", "to_date"),
	                              ("JEW Late Early Application", "application_date", "application_date")):
		if not _day_decision_ready(doctype):
			continue
		rows = frappe.get_all(doctype, filters=[[f_from, "<=", day], [f_to, ">=", day], ["docstatus", "<", 2], ["jew_day_decision", "is", "set"],
		                                        ["jew_day_decision_on", "<", day_start]], fields=["name", "employee", "jew_day_decision"])
		for r in rows:
			if r.jew_day_decision not in DAY_DECISIONS or day in _holiday_dates(r.employee, day, day):
				continue
			if _mark_decided_day(r.employee, day, r.jew_day_decision, "{0} {1}: marked {2} (decided earlier).".format(doctype, r.name, r.jew_day_decision)):
				done += 1
	return done


@frappe.whitelist()
def decide_request_day(kind=None, name=None, decision=None, remarks=None):
	"""App approval screens: decide a Leave / Late-Early / On Duty request by marking the day(s) (see DAY_DECISIONS above)."""
	_require_login()
	doctype = DAY_DECISION_KINDS.get(kind or "")
	if not doctype or not name or decision not in DAY_DECISIONS:
		return _fail("Request and a valid choice are required.", "validation_error")
	if not frappe.db.exists(doctype, name):
		return _fail("Request not found.", "not_found")
	if not _day_decision_ready(doctype):
		return _fail("This option is not set up yet. Please contact admin.", "not_configured")
	remarks = (remarks or "").strip()
	if kind == "leave":
		return _day_decide_leave(name, decision, remarks)
	if kind == "late_early":
		return _day_decide_late_early(name, decision, remarks)
	return _day_decide_on_duty(name, decision, remarks)


def _day_options_leave(actor, employee, name=None):
	if not actor or not _day_decision_ready("Leave Application"):
		return False
	if _sole_approver(employee, name) or actor[0] == "Department Head":
		return True
	return actor[0] == "HR" and _day_decision_to_hr(employee)


def _day_decide_leave(name, decision, remarks):
	doc = frappe.get_doc("Leave Application", name)
	status = _leave_approval_status(doc)
	if doc.docstatus != 0 or status in (APPROVAL_STATUSES["approved"], APPROVAL_STATUSES["cancelled"]) or str(doc.status) in ("Approved", "Cancelled", "Rejected"):
		return _fail("This leave is already finalised.", "already_finalised")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	user = frappe.session.user
	actor = _leave_stage_actor(status, user, employee_doc, name=doc.name)
	if not actor:
		return _fail("You cannot decide this leave at its current stage.", "permission_denied")
	if not _day_options_leave(actor, doc.employee, doc.name):
		return _fail("Here you can only Approve or Reject.", "permission_denied")
	sole = bool(_sole_approver(doc.employee, doc.name))
	level = actor[0]
	if level == "Department Head" and not sole and _day_decision_to_hr(doc.employee):
		# Indore Office: the Dept Head's choice goes to HR (never MD); HR decides with the same choices
		_set_if_has(doc, "dept_head_approved_by", user)
		_set_if_has(doc, "dept_head_approved_on", now_datetime())
		_set_if_has(doc, "dept_head_approval_remarks", _day_reason(decision, "Department Head", remarks))
		doc.jew_day_decision_dh = decision
		doc.jew_hrms_approval_status = APPROVAL_STATUSES["pending_hr"]
		_set_if_has(doc, "current_approval_level", LEAVE_LEVELS["hr"])
		_set_if_has(doc, "owner_stage_started_on", now_datetime())
		doc.status = "Open"
		doc.flags.ignore_validate = True
		doc.save(ignore_permissions=True)
		_notify_stage_advance(doc, employee_doc, "Department Head", _user_display_name(user), APPROVAL_STATUSES["pending_hr"])
		frappe.db.commit()
		return _ok({"approval_status": APPROVAL_STATUSES["pending_hr"]}, "Sent to HR with your choice: {0}.".format(decision))
	stage = "approver" if sole else level
	reason = _day_reason(decision, stage, remarks)
	doc.status = "Rejected"   # the leave itself is not granted - nothing is deducted; the day(s) get the chosen status
	_set_if_has(doc, "jew_hrms_approval_status", APPROVAL_STATUSES["rejected_dept_head"] if level == "Department Head" else APPROVAL_STATUSES["rejected_hr"])
	_set_if_has(doc, "current_approval_level", LEAVE_LEVELS["rejected"])
	_set_if_has(doc, "reject_reason", reason)
	_set_if_has(doc, "rejected_by", user)
	_set_if_has(doc, "rejection_level", level)
	_set_if_has(doc, "rejection_date", now_datetime())
	doc.jew_day_decision = decision
	if level == "Department Head" or sole:
		doc.jew_day_decision_dh = decision
	doc.jew_day_decision_on = now_datetime()
	doc.flags.ignore_permissions = True
	doc.flags.ignore_validate = True
	try:
		if doc.docstatus == 0:
			doc.submit()
		else:
			doc.save(ignore_permissions=True)
	except Exception:
		doc.save(ignore_permissions=True)
	days = _apply_day_decision(doc.employee, doc.from_date, doc.to_date, decision, "Leave {0}: {1}".format(doc.name, reason))
	_notify_rejection(doc, employee_doc, level, reason)
	frappe.db.commit()
	return _ok({"approval_status": doc.get("jew_hrms_approval_status"), "days_marked": days}, reason)


def _day_decide_late_early(name, decision, remarks):
	doc = frappe.get_doc("JEW Late Early Application", name)
	employee_doc = frappe.get_doc("Employee", doc.employee)
	user = frappe.session.user
	sole_user = _is_sole_approver_user(doc.employee, name=doc.name)
	sole = bool(_sole_approver(doc.employee, doc.name))
	to_hr = _day_decision_to_hr(doc.employee) and not sole
	now = get_datetime(now_datetime())
	if doc.status == "Pending":
		if not _is_dept_head_of(user, employee_doc) and not sole_user:
			return _fail("You do not have permission.", "permission_denied")
		stage = "approver" if sole_user else "Department Head"
		doc.dept_head_approved_by, doc.dept_head_approved_on = user, now
		doc.reviewed_by, doc.reviewed_on = user, now
		doc.jew_day_decision_dh = decision
		if to_hr:
			doc.remarks = _day_reason(decision, "Department Head", remarks)
			doc.status = "Pending HR"
			doc.save(ignore_permissions=True)
			_safe_insert_notification(doc.employee, "Late/Early application updated", f"{doc.application_type} on {doc.application_date}: approved by Department Head, pending HR.", "Info", "JEW Late Early Application", doc.name)
			_send_late_early_hr_request_email(doc, employee_doc)
			frappe.db.commit()
			return _ok({"name": doc.name, "status": doc.status}, "Sent to HR with your choice: {0}.".format(decision))
	elif doc.status == "Pending HR":
		if not ((_is_workflow_hr() and to_hr) or sole_user):
			return _fail("Here you can only Approve or Reject.", "permission_denied")
		stage = "approver" if sole_user else "HR"
		doc.hr_approved_by, doc.hr_approved_on = user, now
		doc.reviewed_by, doc.reviewed_on = user, now
	else:
		return _fail("This application has already been decided.", "invalid_status")
	reason = _day_reason(decision, stage, remarks)
	doc.status = "Rejected" if decision == "Absent" else "Approved"
	doc.remarks = reason
	doc.jew_day_decision = decision
	doc.jew_day_decision_on = now
	doc.save(ignore_permissions=True)
	days = _apply_day_decision(doc.employee, doc.application_date, doc.application_date, decision, "{0} {1}: {2}".format(doc.application_type, doc.name, reason))
	_safe_insert_notification(doc.employee, "Late/Early application updated", f"{doc.application_type} on {doc.application_date}: {reason}", "Info", "JEW Late Early Application", doc.name)
	_send_late_early_decision_email(doc, employee_doc, doc.status)
	frappe.db.commit()
	return _ok({"name": doc.name, "status": doc.status, "days_marked": days}, reason)


def _od_day_options_user(employee, status):
	"""May the current user mark the day on this On Duty request? The NP2/6J approver; where Rules Center sends the choice
	to HR (Indore Office) whoever decides the current stage; otherwise only at the Department Head stage (or the one-step
	Dept Head approver) and only the Dept Head himself or a Department Head with the admin role (own staff) - HR / admin
	acting on a Dept Head stage keeps Approve / Reject."""
	if _od_np26_employee(employee) or _day_decision_to_hr(employee):
		return True
	fdh = _od_final_dept_head(employee)
	if not (fdh or status == "Pending Dept Head"):
		return False
	user = str(frappe.session.user).lower()
	dh = str(_employee_dept_head_email(frappe.db.get_value("Employee", employee, ["name", "custom_dept_head_email"], as_dict=True)) or "").lower()
	return user in (dh, str(fdh or "").lower()) or _hod_scope() is not None


def _day_options_on_duty(row):
	"""row: Attendance Request with employee + jew_od_status, shown to the current user in the pending On Duty screen."""
	if not _day_decision_ready("Attendance Request"):
		return False
	return _od_day_options_user(row.get("employee"), row.get("jew_od_status"))


def _day_decide_on_duty(name, decision, remarks):
	doc = frappe.get_doc("Attendance Request", name)
	status = doc.jew_od_status
	if doc.docstatus != 0 or status not in ("Pending Dept Head", "Pending"):
		return _fail("This request has already been decided.", "invalid_status")
	employee_doc = frappe.get_doc("Employee", doc.employee)
	user = str(frappe.session.user).lower()
	np26 = _od_np26_employee(doc.employee)
	one_step = np26 or bool(_od_final_dept_head(employee_doc))
	allowed = user in [e.lower() for e in (_od_stage_recipients(doc, employee_doc) or [])] or (_can_access_admin() and _in_hod_scope(doc.employee))
	if np26 and not _od_is_approver():
		return _fail("Only the On Duty approver (Bharat Jha) can approve or reject an NP2 / 6J On Duty request.", "permission_denied")
	if not np26 and not allowed:
		return _fail("You do not have permission for this employee.", "permission_denied")
	if not _od_day_options_user(doc.employee, status):
		return _fail("Here you can only Approve or Reject.", "permission_denied")
	if one_step:
		stage = "approver" if np26 else "Department Head"
	elif status == "Pending Dept Head":
		stage = "Department Head"
	else:
		if not _day_decision_to_hr(doc.employee):
			return _fail("Here you can only Approve or Reject.", "permission_denied")
		stage = "HR"
	date_range = "{0} to {1}".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date))
	doc.flags.ignore_validate = True   # only the decision fields change; HRMS request checks must not block it (nothing is submitted)
	if stage == "Department Head" and not one_step and _day_decision_to_hr(doc.employee):
		# Indore Office: the Dept Head's choice goes to the final approver (HR) with the same choices
		doc.jew_day_decision_dh = decision
		doc.jew_od_remarks = _day_reason(decision, "Department Head", remarks)
		doc.jew_od_status = "Pending"
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		try:
			_send_on_duty_request_email(doc, employee_doc)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "JEW HRMS OD forward email failed")
		_safe_insert_notification(doc.employee, "On Duty forwarded", f"On Duty {date_range}: Department Head approved; pending final approval.", "Info", "Attendance Request", doc.name)
		return _ok({"name": doc.name, "status": "Pending"}, "Sent to HR with your choice: {0}.".format(decision))
	reason = _day_reason(decision, stage, remarks)
	# the request is closed without submitting it to HRMS (that would mark the days Present by itself); the chosen status is marked below
	doc.jew_od_status = "Rejected" if decision == "Absent" else "Approved"
	doc.jew_od_remarks = reason
	doc.jew_day_decision = decision
	if stage in ("Department Head", "approver"):
		doc.jew_day_decision_dh = decision
	doc.jew_day_decision_on = now_datetime()
	doc.save(ignore_permissions=True)
	doc.add_comment("Info", "On Duty {0} by {1}: {2}".format(doc.jew_od_status, _user_display_name(frappe.session.user), reason))
	days = _apply_day_decision(doc.employee, doc.from_date, doc.to_date, decision, "On Duty {0}: {1}".format(doc.name, reason))
	frappe.db.commit()
	_safe_insert_notification(doc.employee, "On Duty request updated", f"On Duty {date_range}: {reason}", "Info", "Attendance Request", doc.name)
	return _ok({"name": doc.name, "status": doc.jew_od_status, "days_marked": days}, reason)


@frappe.whitelist(allow_guest=True)
def confirm_late_early_email_action(token=None, action=None, remarks=None, csrf_token=None):
	"""POST target of the late_early_email_action page (one-click email
	Approve/Reject) — same scheme as confirm_leave_email_action. Runs as the
	token's intended approver, reusing decide_late_early (so the same two-stage
	permission checks + next-stage email apply as an in-app decision). Redirects
	back to a result page."""
	from urllib.parse import urlencode
	def _redirect(**params):
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = "/late_early_email_action?" + urlencode({k: v for k, v in params.items() if v not in (None, "")})
	doc, error = _validate_late_early_email_action_token(token, action)
	if not doc:
		return _redirect(done=1, ok=0, msg=error or "This link is not valid.")
	if action == "reject" and not (remarks and str(remarks).strip()):
		return _redirect(action="reject", token=token, missing_remarks=1)
	acting_user = doc.get("email_action_token_user") or frappe.session.user
	orig_user = frappe.session.user
	try:
		frappe.set_user(acting_user)
		if action == "approve":
			res = decide_late_early(name=doc.name, decision="Approved", remarks=remarks)
		elif action == "reject":
			res = decide_late_early(name=doc.name, decision="Rejected", remarks=remarks)
		else:
			res = {"ok": False, "message": "Unknown action."}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS confirm_late_early_email_action failed")
		res = {"ok": False, "message": "Could not complete this action."}
	finally:
		frappe.set_user(orig_user)
	ok = bool(res.get("ok"))
	return _redirect(done=1, ok=1 if ok else 0, msg=res.get("message") or ("Done." if ok else "Could not complete this action."))


@frappe.whitelist()
def hr_update_salary_slip_amounts(salary_slip=None, earnings=None, deductions=None):
	"""HR tool (desk + mobile): directly set earning/deduction amounts on a Salary
	Slip - including a submitted one - WITHOUT triggering ERPNext's auto
	recalculation, so a manual HR correction sticks (ERPNext would otherwise
	recompute everything from the Salary Structure + attendance on a normal save).
	Uses the same raw, no-GL post-submit patch the monthly generator already relies
	on. earnings / deductions are {component: amount} maps (JSON string or dict).
	HR roles only; every change is recorded on the slip's timeline."""
	roles = set(_roles())
	allowed = {"HR Manager", "HR User", "System Manager", "JEW HRMS HR", "JEW HRMS Admin", "JEW HRMS Owner"}
	if not (roles & allowed) or _hod_scope() is not None:
		frappe.throw(_("You are not permitted to edit salary amounts."))
	if not salary_slip or not frappe.db.exists("Salary Slip", salary_slip):
		frappe.throw(_("Salary Slip not found."))
	earnings = json.loads(earnings) if isinstance(earnings, str) else (earnings or {})
	deductions = json.loads(deductions) if isinstance(deductions, str) else (deductions or {})
	docstatus = frappe.db.get_value("Salary Slip", salary_slip, "docstatus")

	def _apply(parentfield, data):
		existing = {
			d.salary_component: d.name
			for d in frappe.get_all(
				"Salary Detail",
				filters={"parent": salary_slip, "parentfield": parentfield},
				fields=["name", "salary_component"],
			)
		}
		changes = []
		for comp, amt in (data or {}).items():
			amt = flt(amt)
			if comp in existing:
				old = flt(frappe.db.get_value("Salary Detail", existing[comp], "amount"))
				if old != amt:
					frappe.db.set_value("Salary Detail", existing[comp], "amount", amt, update_modified=False)
					changes.append("%s: %s -> %s" % (comp, old, amt))
			elif amt:
				ab = frappe.db.get_value("Salary Component", comp, "salary_component_abbr")
				if not ab:
					continue
				frappe.get_doc({
					"doctype": "Salary Detail", "parenttype": "Salary Slip", "parent": salary_slip,
					"parentfield": parentfield, "salary_component": comp, "abbr": ab,
					"amount": amt, "docstatus": docstatus,
				}).insert(ignore_permissions=True)
				changes.append("%s: (new) %s" % (comp, amt))
		return changes

	changes = _apply("earnings", earnings) + _apply("deductions", deductions)
	rows = frappe.get_all("Salary Detail", filters={"parent": salary_slip}, fields=["parentfield", "amount"])
	gross = sum(flt(r.amount) for r in rows if r.parentfield == "earnings")
	ded = sum(flt(r.amount) for r in rows if r.parentfield == "deductions")
	net = gross - ded
	frappe.db.set_value("Salary Slip", salary_slip, {
		"gross_pay": gross, "total_deduction": ded, "net_pay": net, "rounded_total": round(net),
	}, update_modified=False)
	if changes:
		frappe.get_doc("Salary Slip", salary_slip).add_comment(
			"Info", _("HR edited salary amounts ({0}): {1}").format(frappe.session.user, "; ".join(changes))
		)
	frappe.db.commit()
	return _ok({"gross_pay": gross, "total_deduction": ded, "net_pay": net}, "Salary amounts updated.")


# ---------------------------------------------------------------------------
# Daily Staff Attendance Report - emailed to HR (+ extra recipients) each morning
# at 10:00 (Asia/Kolkata, via hooks cron) for the PREVIOUS day. Table format mirrors
# the manual "Daily Attendance Report - STAFF" sheet: SN, E.Code, Name, Shift,
# In Time, Out Time, Status. Fixed staff list (HR tells us when it changes).
# ---------------------------------------------------------------------------

DAILY_STAFF_ATTENDANCE_EMPLOYEES = [
	"HR-EMP-00588",  # Varun Misar
	"HR-EMP-00585",  # Mayur Ganwir
	"HR-EMP-00590",  # Mayur Kaushal
	"HR-EMP-00396",  # Prakash Shukla
	"HR-EMP-00527",  # Prashant Pandey
	"HR-EMP-00302",  # Mayank Gangwal
	"HR-EMP-00130",  # Dharmendra Tiwari
	"HR-EMP-00391",  # Durgesh Joshi
	"HR-EMP-00591",  # Vishnu Dangi
	"HR-EMP-00587",  # Roshni Jain
	"HR-EMP-00584",  # Akshay Nandankar
	"HR-EMP-00133",  # Pinkesh Chouriya
	"HR-EMP-00535",  # Ajay Mishra
	"HR-EMP-00592",  # Gajendra Vyas
	"HR-EMP-00393",  # Rishabh Shriwas
	"HR-EMP-00377",  # Abhijeet Jha
	"HR-EMP-00389",  # Nandkishor Kochkar
	"HR-EMP-00397",  # Kavita Kochle
	"HR-EMP-00394",  # Suraj Malviya
	"HR-EMP-00390",  # Shubhangi Pawar
	"HR-EMP-00386",  # Poojashree Sahu
	"HR-EMP-00583",  # Vinayak Badodiya
	"HR-EMP-00732",  # Ankit Meena
	"HR-EMP-00581",  # Mahesh Rawat
	"HR-EMP-00620",  # Ekansh Gome
	"HR-EMP-00769",  # Prashant Nagar
]

# Extra recipients beyond everyone holding the "JEW HRMS HR" role (_hr_emails()).
DAILY_STAFF_ATTENDANCE_EXTRA_RECIPIENTS = [
	"sunil.surana@jewonline.in",
	"kavita.kochle@thesvsgroup.org",
]


def _hhmm(t):
	return str(t)[11:16] if t else ""


def _daily_staff_attendance_rows(date_value):
	d = getdate(date_value)
	start = "{0} 00:00:00".format(d)
	end = "{0} 23:59:59".format(d)
	rows = []
	sn = 0
	for emp in _rule_list("n.daily_emp", DAILY_STAFF_ATTENDANCE_EMPLOYEES):
		info = frappe.db.get_value(
			"Employee", emp,
			["employee_name", "default_shift", "attendance_device_id", "status"],
			as_dict=True,
		)
		if not info:
			continue
		sn += 1
		att = frappe.db.get_value(
			"Attendance", {"employee": emp, "attendance_date": d, "docstatus": 1},
			["status", "shift", "in_time", "out_time"], as_dict=True,
		)
		status = att.status if att else "Absent"
		shift = (att.shift if (att and att.shift) else info.default_shift) or ""
		intime = _hhmm(att.in_time) if (att and att.in_time) else ""
		outtime = _hhmm(att.out_time) if (att and att.out_time) else ""
		if not intime:
			ci = frappe.get_all(
				"Employee Checkin",
				filters={"employee": emp, "time": ["between", [start, end]]},
				fields=["log_type", "time"], order_by="time",
			)
			if ci:
				ins = [c.time for c in ci if (c.log_type or "").upper().startswith("IN")] or [c.time for c in ci]
				outs = [c.time for c in ci if (c.log_type or "").upper().startswith("OUT")]
				if ins:
					intime = _hhmm(min(ins))
				if outs:
					outtime = _hhmm(max(outs))
				elif ci:
					outtime = _hhmm(max(c.time for c in ci))
				if (not att) and ci:
					status = "Present"
		if status in ("Absent", "On Leave"):
			intime = ""
			outtime = ""
		rows.append({
			"sn": sn,
			"ecode": emp,
			"name": info.employee_name or emp,
			"shift": shift,
			"in": intime or "-",
			"out": outtime or "-",
			"status": status,
		})
	return rows


def _daily_staff_attendance_html(date_value):
	d = getdate(date_value)
	rows = _daily_staff_attendance_rows(d)
	present = sum(1 for r in rows if r["status"] == "Present")
	absent = sum(1 for r in rows if r["status"] == "Absent")
	th = "padding:6px 9px;border:1px solid #444;background:#eef2f7;text-align:left;font-size:12px;white-space:nowrap"
	tdp = "padding:5px 9px;border:1px solid #444;font-size:12px"
	heads = ["SN", "Employee ID", "Name", "Shift", "In Time", "Out Time", "Status"]
	header = "".join("<th style=\"{0}\">{1}</th>".format(th, h) for h in heads)
	body = []
	for r in rows:
		if r["status"] == "Present":
			color = "#1a7f37"
		elif r["status"] == "Absent":
			color = "#b00020"
		else:
			color = "#b5830a"
		cells = "".join(
			"<td style=\"{0}\">{1}</td>".format(tdp, v)
			for v in [r["sn"], r["ecode"], r["name"], r["shift"], r["in"], r["out"]]
		)
		cells += "<td style=\"{0};color:{1};font-weight:bold\">{2}</td>".format(tdp, color, r["status"])
		body.append("<tr>{0}</tr>".format(cells))
	return (
		"<div style=\"font-family:Arial,sans-serif\">"
		"<h3 style=\"margin:0 0 4px\">Daily Attendance Report - STAFF</h3>"
		"<p style=\"margin:0 0 10px;color:#444\"><b>{date}</b> &nbsp;|&nbsp; "
		"Present: <b>{present}</b> &nbsp; Absent: <b>{absent}</b> &nbsp; Total: <b>{total}</b></p>"
		"<table style=\"border-collapse:collapse\"><thead><tr>{header}</tr></thead>"
		"<tbody>{body}</tbody></table>"
		"<p style=\"margin-top:10px;color:#888;font-size:11px\">Auto-generated by HRMS.</p></div>"
	).format(
		date=formatdate(d), present=present, absent=absent, total=len(rows),
		header=header, body="".join(body),
	)


@frappe.whitelist()
def send_daily_staff_attendance(for_date=None, test_recipient=None):
	"""Email the STAFF daily-attendance table (SN/E.Code/Name/Shift/In/Out/Status).
	Scheduled daily at 10:00 Asia/Kolkata (hooks cron) and then reports YESTERDAY.
	for_date re-sends a specific day; test_recipient sends only to that one address
	(preview). Recipients otherwise = everyone with the JEW HRMS HR role plus
	DAILY_STAFF_ATTENDANCE_EXTRA_RECIPIENTS. JEWPL site only (scheduler runs per-site)."""
	if frappe.local.site != "jewipl.duxdigitech.in":
		return
	# 2026-10-10 only: that day was sent manually to a one-off list (sunil excluded),
	# so skip the scheduled auto-run that single day.
	if not for_date and getdate(today()) == getdate("2026-10-10"):
		return
	d = getdate(for_date) if for_date else add_days(getdate(today()), -1)
	html = _daily_staff_attendance_html(d)
	if test_recipient:
		recipients = [test_recipient]
	else:
		recipients = list(dict.fromkeys(_rule_list("n.daily_to", DAILY_STAFF_ATTENDANCE_EXTRA_RECIPIENTS)))
	recipients = [r for r in recipients if r]
	if not recipients:
		frappe.log_error("No recipients for daily staff attendance", "JEW HRMS daily attendance")
		return
	try:
		frappe.sendmail(
			recipients=recipients,
			subject="Daily Attendance Report - STAFF ({0})".format(formatdate(d)),
			message=html,
			sender=_hrms_sender_email(),
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS daily attendance email failed")
	return _ok({"sent_to": recipients, "date": str(d)}, "Daily staff attendance sent.")


def send_birthday_hr_notice():
	"""Daily. Emails ONLY HR (everyone holding the JEW HRMS HR role) the list of
	employees whose birthday is today - no other employee is notified. Mirrors
	send_work_anniversary_hr_notice. JEWPL site only (scheduler hooks run on every
	site that has this app installed)."""
	if frappe.local.site != "jewipl.duxdigitech.in":
		return
	recipients = _rule_list("n.bday", ["kavita.kochle@thesvsgroup.org"])
	from hrms.controllers.employee_reminders import get_employees_having_an_event_today
	by_company = get_employees_having_an_event_today("birthday")
	rows = []
	for company, persons in (by_company or {}).items():
		for p in persons:
			name = frappe.utils.escape_html(p.get("name") or p.get("employee_name") or "")
			suffix = " - {0}".format(frappe.utils.escape_html(company)) if company else ""
			rows.append("<li><strong>{0}</strong>{1}</li>".format(name, suffix))
	if not rows:
		return
	message = "<p>Birthday today - please wish:</p><ul>{0}</ul>".format("".join(rows))
	try:
		frappe.sendmail(
			recipients=recipients,
			subject="Birthday Reminder (HR)",
			message=message,
			sender=_hrms_sender_email(),
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS birthday HR notice failed")


def _notify_hr_leave_applied(doc, employee_doc, status):
	"""Information-only email to HR whenever a leave is applied, so HR always knows
	who requested leave even while it is still pending the Dept Head / MD. Skipped
	when HR is already the current approver (they then get the approval request
	itself). Best-effort - never breaks the leave insert."""
	try:
		if status in (APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]):
			return
		recipients = _hr_emails()
		if not recipients:
			return
		if doc.from_date == doc.to_date:
			date_range = _fmt_dmy(doc.from_date)
		else:
			date_range = "{0} to {1}".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date))
		stage_label = {
			APPROVAL_STATUSES["pending_dept_head"]: "Department Head",
			APPROVAL_STATUSES["pending_md"]: "MD",
		}.get(status, "the approver")
		emp_name = employee_doc.employee_name or employee_doc.name
		message = (
			"<p><strong>{emp}</strong> has applied for <strong>{lt}</strong> leave "
			"from <strong>{dates}</strong>.</p>"
			"<p><strong>Reason:</strong> {reason}</p>"
			"<p style=\"color:#64707a;font-size:12.5px;margin-top:14px;\">"
			"Currently pending {stage} approval. This is an information-only notice to HR "
			"(no action needed here).</p>"
		).format(
			emp=frappe.utils.escape_html(emp_name),
			lt=frappe.utils.escape_html(doc.leave_type or "-"),
			dates=date_range,
			reason=frappe.utils.escape_html(doc.get("description") or doc.get("reason") or "-"),
			stage=stage_label,
		)
		frappe.sendmail(
			recipients=recipients,
			subject="Leave applied: {0} ({1})".format(emp_name, date_range),
			message=message,
			sender=_hrms_sender_email(),
			reference_doctype=doc.doctype,
			reference_name=doc.name,
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS HR leave-applied notice failed")


def _notify_dept_head_leave_applied(doc, employee_doc, status):
	"""Information-only email to the employee's Department Head when a leave skips
	straight to HR (same-day / backdated application) - so the Dept Head still knows
	their report applied, even though they are not the approver for that case. For
	normal future-dated leaves the Dept Head is the first approver and already gets
	the approval request, so this only fires for the HR-direct case. Best-effort."""
	try:
		if status not in (APPROVAL_STATUSES["pending_hr"], APPROVAL_STATUSES["pending_admin"]):
			return
		dh = _employee_dept_head_email(employee_doc)
		if not dh:
			return
		if doc.from_date == doc.to_date:
			date_range = _fmt_dmy(doc.from_date)
		else:
			date_range = "{0} to {1}".format(_fmt_dmy(doc.from_date), _fmt_dmy(doc.to_date))
		emp_name = employee_doc.employee_name or employee_doc.name
		message = (
			"<p><strong>{emp}</strong> has applied for <strong>{lt}</strong> leave "
			"from <strong>{dates}</strong> (same-day / backdated).</p>"
			"<p><strong>Reason:</strong> {reason}</p>"
			"<p style=\"color:#64707a;font-size:12.5px;margin-top:14px;\">"
			"This request is going directly to HR for approval. This is an "
			"information-only notice to you as Department Head (no action needed here).</p>"
		).format(
			emp=frappe.utils.escape_html(emp_name),
			lt=frappe.utils.escape_html(doc.leave_type or "-"),
			dates=date_range,
			reason=frappe.utils.escape_html(doc.get("description") or doc.get("reason") or "-"),
		)
		frappe.sendmail(
			recipients=[dh],
			subject="Leave applied (to HR): {0} ({1})".format(emp_name, date_range),
			message=message,
			sender=_hrms_sender_email(),
			reference_doctype=doc.doctype,
			reference_name=doc.name,
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS dept-head leave-applied notice failed")
