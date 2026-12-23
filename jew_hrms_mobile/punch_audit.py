"""Punch audit - the evidence behind every attendance punch.

mark_attendance calls record_punch() right after the Employee Checkin is committed. It stores, per punch: a
small private photo, the face distance, the matched geofence + distance, the device (an install id sent by the
app + model/OS/browser parsed from the User-Agent), the IP address and the phone-clock drift. The "Punch audit"
desk page (page/jew_punch_audit) reads it through the whitelisted functions below.

Design rules
  * record_punch NEVER raises and NEVER blocks a punch: any failure is logged and swallowed.
  * Flags are COMPUTED at read time from the stored rows (nothing about a flag is persisted), so the rules can
    change without touching data. They are signals for HR, never verdicts, and nothing is blocked by them.
  * Punches made before capture started (and HR-entered manual punches) still appear: time, location and a
    GPS-pattern check come from the Employee Checkin itself; photo / device / IP / drift are simply empty.
  * Photos are private files served only through get_punch_photo (role-checked). They are deleted after the
    retention period (default 90 days, set from the page); the audit row itself is kept.
"""
from __future__ import annotations

import base64
import io
import json
import math
import os
import re
import statistics
from collections import Counter, defaultdict

import frappe
from jew_hrms_mobile.rules import live as _hr_live
from frappe import _
from frappe.desk.utils import provide_binary_file
from frappe.utils import add_days, cint, flt, get_datetime, get_url, getdate, now_datetime, today
from frappe.utils.file_manager import save_file
from frappe.utils.xlsxutils import make_xlsx

DOCTYPE = "JEW Punch Audit"
FULL_VIEW_ROLE = "JEW HRMS Punch Audit Full"   # sees every employee + all filters on the page, WITHOUT any other HR / Admin right
AUDIT_ROLES = {"System Manager", "JEW HRMS Admin", "JEW HRMS HR", "JEW HRMS Owner", FULL_VIEW_ROLE}
# A user who holds this role sees ONLY their own team on the page (everyone whose Dept Head Email is theirs, plus the teams of
# those people in turn, e.g. Bharat -> Pawan -> Pawan's employees), whatever other roles they have. Users without it see everyone.
TEAM_ONLY_ROLE = "JEW HRMS Punch Audit Team Only"
VIEW_ROLES = AUDIT_ROLES | {TEAM_ONLY_ROLE}

DRIFT_SECONDS = 120            # phone clock this far from the server is flagged
DRIFT_HIGH_SECONDS = 600
FLAT_SD = 0.006                # face distance std-dev below this over the last PATTERN_WINDOW punches = "flat"
CENTRE_METRES = 3              # median distance from the site centre below this = "GPS at centre"
PATTERN_WINDOW = 6
PATTERN_DAYS = 30
PRIMARY_DEVICE_DAYS = 60
PRIMARY_MIN_ROWS = 5           # an employee needs this many captured punches before "new device" can fire
MAX_RANGE_DAYS = 92
PHOTO_MAX_SIDE = 640           # longer side of the stored photo; a details strip is added below it
PHOTO_QUALITY = 80
RETENTION_KEY = "jew_punch_audit_retention_days"
PROJECT_LOCK_KEY = "jew_punch_audit_user_projects"   # site_config: {"user@email": ["PROJ-0003", ...]} -> that user sees only these projects
DEFAULT_RETENTION_DAYS = 90
RETENTION_CHOICES = (30, 60, 90, 180, 365)
MOBILE_DEVICE_ID = "JEW HRMS Mobile"


# ----------------------------------------------------------------------------- helpers
def _api():
	from jew_hrms_mobile import api

	return api


def _require_access():
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Login required"), frappe.PermissionError)
	if user == "Administrator":
		return
	if set(frappe.get_roles(user)) & VIEW_ROLES:
		return
	# A Department Head (the leave approver set as "Dept Head Email" on an employee) may always see their own team.
	if _is_dept_head(user):
		return
	frappe.throw(_("You do not have permission to view the punch audit."), frappe.PermissionError)


def _user_emails(user):
	emails = {str(user).strip().lower()}
	ue = frappe.db.get_value("User", user, "email")
	if ue:
		emails.add(str(ue).strip().lower())
	return emails


def _is_dept_head(user):
	"""True when `user` is the Department Head / leave approver (custom_dept_head_email) of at least one active employee."""
	if not user or user == "Guest":
		return False
	return bool(frappe.db.sql("select 1 from `tabEmployee` where status = 'Active' and lower(ifnull(custom_dept_head_email, '')) in %s limit 1",
	                          [tuple(_user_emails(user))]))


def _team_ids(user):
	"""Employee ids that report to `user` through the Dept Head Email chain (the user's direct reports, then the reports of
	each of those people, up to 4 levels). Matches on the user's login/email and each employee's user_id / personal /
	company / preferred email."""
	emails = _user_emails(user)
	seen, level = set(), emails
	for _depth in range(max(cint(_hr_live("a.depth", 4)), 1)):
		if not level:
			break
		new = [r[0] for r in frappe.db.sql("select name from `tabEmployee` where lower(ifnull(custom_dept_head_email, '')) in %s", [tuple(level)]) if r[0] not in seen]
		if not new:
			break
		seen.update(new)
		level = set()
		for row in frappe.db.sql("select user_id, personal_email, company_email, prefered_email from `tabEmployee` where name in %s", [tuple(new)]):
			for x in row:
				if x:
					level.add(str(x).strip().lower())
	return seen


def _scope():
	"""None = the user sees every employee; otherwise the set of employee ids they may see.
	  * TEAM_ONLY_ROLE                       -> own team only (even with an HR / Admin role)
	  * HR / Admin / MD / System Manager     -> everyone
	  * anyone else who got in (a Dept Head) -> own team only
	Computed once per request (the page calls it for every row)."""
	user = frappe.session.user
	if not user or user in ("Administrator", "Guest"):
		return None
	cached = getattr(frappe.local, "jew_punch_audit_scope", None)
	if cached and cached[0] == user:
		return cached[1]
	roles = set(frappe.get_roles(user))
	sc = _team_ids(user) if (TEAM_ONLY_ROLE in roles or not (roles & AUDIT_ROLES)) else None
	# 16 Dec 2026: a view-only staff list (site_config jew_attendance_viewers, e.g. a supervisor's valvemen / guards) adds those
	# employees to a team-only view
	if sc is not None:
		try:
			extra = _api()._attendance_viewer_ids(user)
		except Exception:
			extra = set()
		if extra:
			sc = set(sc) | extra
	lock = _project_lock(user)
	if lock is not None:
		allowed = set(frappe.get_all("Employee", filters={"custom_project": ["in", sorted(lock)]}, pluck="name")) if lock else set()
		sc = allowed if sc is None else set(sc) & allowed
	frappe.local.jew_punch_audit_scope = (user, sc)
	return sc


def _project_lock(user):
	"""Project ids (Employee.custom_project) this user is locked to on the page, or None = no lock.
	site_config PROJECT_LOCK_KEY = {"user@email": ["PROJ-0003", ...]}. A locked user only ever sees employees of those
	projects, even if someone from another project later gets them as Dept Head (applied on top of the team / everyone scope)."""
	conf = _hr_live("appr.hod_projects", frappe.conf.get(PROJECT_LOCK_KEY))
	if not conf or not isinstance(conf, dict) or not frappe.db.has_column("Employee", "custom_project"):
		return None
	emails, projs, found = _user_emails(user), set(), False
	for key, val in conf.items():
		if str(key).strip().lower() in emails:
			found = True
			projs.update(str(p).strip() for p in (val if isinstance(val, (list, tuple)) else [val]) if p)
	return projs if found else None


def _viewer():
	"""Who is looking and how much they can see - shown on the page ("Your team · 100 employees")."""
	sc = _scope()
	team = 0
	if sc:
		team = cint(frappe.db.count("Employee", {"status": "Active", "name": ["in", list(sc)]}))
	return {"user": frappe.session.user, "scope": "all" if sc is None else "team", "team_size": team}


def sync_dept_head_access(emails=None):
	"""Give every Department Head (custom_dept_head_email on an active employee) the page role TEAM_ONLY_ROLE so they can
	open the Punch audit page and see their own team. Heads who already see everyone (HR / Admin / MD / System Manager)
	are left alone - the team-only role would narrow their view. Never removes a role. Returns the users it changed."""
	if not frappe.db.exists("Role", TEAM_ONLY_ROLE) or not frappe.db.has_column("Employee", "custom_dept_head_email"):
		return []          # a site without the punch-audit team setup
	if emails is None:
		emails = [r[0] for r in frappe.db.sql("select distinct lower(trim(custom_dept_head_email)) from `tabEmployee` where status = 'Active' and ifnull(custom_dept_head_email, '') like '%%@%%'")]
	changed = []
	for em in {str(e or "").strip().lower() for e in emails if e}:
		user = frappe.db.get_value("User", {"name": em}, "name") or frappe.db.get_value("User", {"email": em}, "name")
		if not user or user in ("Administrator", "Guest") or not cint(frappe.db.get_value("User", user, "enabled")):
			continue
		roles = set(frappe.get_roles(user))
		if TEAM_ONLY_ROLE in roles or roles & AUDIT_ROLES:
			continue
		u = frappe.get_doc("User", user)
		u.append("roles", {"role": TEAM_ONLY_ROLE})
		u.save(ignore_permissions=True)
		changed.append(user)
	return changed


def on_employee_update(doc, method=None):
	"""Employee on_update hook: a newly set Dept Head gets page access straight away. Never blocks the save."""
	try:
		em = (doc.get("custom_dept_head_email") or "").strip()
		if em and "@" in em and doc.get("status") == "Active":
			sync_dept_head_access([em])
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS punch audit dept head access sync failed")


def _in_scope(emp):
	sc = _scope()
	return sc is None or emp in sc


def _check_scope(emp):
	if not _in_scope(emp):
		frappe.throw(_("This employee is not in your team."), frappe.PermissionError)


def _clean_device_id(value):
	value = re.sub(r"[^A-Za-z0-9_-]", "", str(value or ""))[:64]
	return value or None


def _parse_ua(ua):
	"""(model, os, browser) from a User-Agent string. Best effort - any piece may be None."""
	ua = ua or ""
	model = os_ver = browser = None
	m = re.search(r"Android\s+([\d.]+)", ua)
	if m:
		os_ver = "Android " + m.group(1)
		mm = re.search(r"Android\s+[\d.]+;\s*([^;)]+?)(?:\s+Build/|[;)])", ua)
		if mm:
			model = mm.group(1).strip()
			if model.upper() == "K":      # Chrome's reduced User-Agent hides the real model behind "K"
				model = "Android phone"
	else:
		mi = re.search(r"\((iPhone|iPad)[^)]*?OS\s+([\d_]+)", ua)
		if mi:
			model = mi.group(1)
			os_ver = "iOS " + mi.group(2).replace("_", ".")
		elif "Windows NT" in ua:
			os_ver, model = "Windows", "PC"
		elif "Mac OS X" in ua:
			os_ver, model = "macOS", "Mac"
		elif "Linux" in ua:
			os_ver, model = "Linux", "PC"
	mb = re.search(r"(Edg|Chrome|CriOS|Firefox|FxiOS)/(\d+)", ua)
	if mb:
		name = {"Edg": "Edge", "CriOS": "Chrome", "FxiOS": "Firefox"}.get(mb.group(1), mb.group(1))
		browser = ("WebView / " if "; wv)" in ua else "") + name + " " + mb.group(2)
	elif "Safari/" in ua and "Version/" in ua:
		mv = re.search(r"Version/([\d.]+)", ua)
		browser = "Safari " + (mv.group(1) if mv else "")
	return model, os_ver, browser


def _open_image(payload):
	"""Base64 / data-URL image -> RGB PIL image scaled to at most PHOTO_MAX_SIDE, or None."""
	if not payload:
		return None
	try:
		from PIL import Image

		s = str(payload).strip()
		if s.startswith("data:") and "," in s:
			s = s.split(",", 1)[1]
		img = Image.open(io.BytesIO(base64.b64decode(s)))
		img.load()
		img = img.convert("RGB")
		img.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
		return img
	except Exception:
		return None


_STAMP_FONTS = {
	False: ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
	        "LiberationSans-Regular.ttf", "DejaVuSans.ttf"),
	True: ("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
	       "LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"),
}


def _stamp_font(bold, size):
	from PIL import ImageFont

	for path in _STAMP_FONTS[bool(bold)]:
		try:
			return ImageFont.truetype(path, size)
		except Exception:
			continue
	return None


def _fit_text(draw, text, font, width):
	text = str(text or "")
	if draw.textlength(text, font=font) <= width:
		return text
	while text and draw.textlength(text + "…", font=font) > width:
		text = text[:-1]
	return text.rstrip() + "…"


def _stamp_image(img, info):
	"""Add a details strip BELOW the photo (so no part of the face is covered): employee, ID, department, punch type,
	date + time, matched location + distance and GPS. Returns a new image, or None when no font is available."""
	from PIL import Image, ImageDraw

	W, H = img.size
	fs = max(12, int(round(W / 32.0)))
	f_name, f_bold, f_reg, f_tag = _stamp_font(True, fs + 4), _stamp_font(True, fs), _stamp_font(False, fs), _stamp_font(True, max(11, fs - 1))
	if not (f_name and f_bold and f_reg and f_tag):
		return None
	BG, WHITE, SOFT, TEAL, IRIS = (18, 19, 31), (244, 245, 250), (172, 178, 202), (45, 212, 191), (99, 102, 241)
	pad, line_h = int(fs * 0.85), int(fs * 1.42)
	rows = [(info.get("l2"), f_reg, SOFT), (info.get("l3"), f_bold, TEAL), (info.get("l4"), f_reg, WHITE), (info.get("l5"), f_reg, SOFT)]
	rows = [r for r in rows if r[0]]
	strip_h = 3 + pad + int((fs + 4) * 1.5) + len(rows) * line_h + pad
	canvas = Image.new("RGB", (W, H + strip_h), BG)
	canvas.paste(img, (0, 0))
	d = ImageDraw.Draw(canvas)
	d.rectangle([0, H, W, H + 2], fill=IRIS)
	y = H + 3 + pad
	tag = str(info.get("tag") or "").upper()
	tag_w = 0
	if tag:
		tw = int(d.textlength(tag, font=f_tag))
		tag_w, th = tw + int(fs * 1.2), int(fs * 1.55)
		x0 = W - pad - tag_w
		d.rounded_rectangle([x0, y, x0 + tag_w, y + th], radius=th // 2, fill=TEAL if tag == "IN" else IRIS)
		d.text((x0 + (tag_w - tw) // 2, y + th // 2), tag, font=f_tag, fill=(10, 12, 24) if tag == "IN" else WHITE, anchor="lm")
	d.text((pad, y), _fit_text(d, info.get("name"), f_name, W - 2 * pad - tag_w - fs), font=f_name, fill=WHITE)
	y += int((fs + 4) * 1.5)
	for text, font, colour in rows:
		d.text((pad, y), _fit_text(d, text, font, W - 2 * pad), font=font, fill=colour)
		y += line_h
	return canvas


def _stamp_info(employee, log_type, checkin, near, accuracy):
	"""The lines printed on the stored photo. Best effort: returns None if anything about it fails."""
	try:
		dept = re.sub(r"\s+-\s+[A-Za-z0-9]{2,8}$", "", str(employee.get("department") or "")).strip()
		t = get_datetime(checkin.time)
		loc = (near.get("location_name") or near.get("name") or "").strip()
		if loc and near.get("distance_meter") is not None:
			loc += "  ·  %.1f m of %d m" % (flt(near.get("distance_meter")), round(flt(near.get("radius_meter"))))
		lat, lon = flt(checkin.get("latitude")), flt(checkin.get("longitude"))
		gps = ""
		if lat and lon:
			gps = "GPS %.5f, %.5f" % (lat, lon) + ("  ±%d m" % round(flt(accuracy)) if flt(accuracy) else "")
		return {
			"name": employee.employee_name or employee.name,
			"tag": log_type,
			"l2": "  ·  ".join(x for x in (employee.name, dept, str(employee.get("designation") or "").strip()) if x),
			"l3": t.strftime("%a %d/%m/%Y  ·  %H:%M:%S"),
			"l4": loc,
			"l5": gps,
		}
	except Exception:
		return None


def _photo_jpeg(payload, info=None):
	"""Base64 / data-URL image -> JPEG bytes. With `info` the employee / time / location details strip is added below
	the photo; if stamping fails for any reason the plain photo is stored instead."""
	img = _open_image(payload)
	if img is None:
		return None
	try:
		if info:
			stamped = _stamp_image(img, info)
			if stamped is not None:
				img = stamped
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS punch audit stamp failed")
	try:
		out = io.BytesIO()
		img.save(out, format="JPEG", quality=PHOTO_QUALITY, optimize=True)
		return out.getvalue()
	except Exception:
		return None


def _resize_jpeg(payload):
	return _photo_jpeg(payload)


def _source_of(device_id):
	if device_id == MOBILE_DEVICE_ID:
		return "Mobile"
	if not device_id or str(device_id).lower().startswith("manual"):
		return "HR Manual"
	return str(device_id)


def _face_limit():
	try:
		from jew_hrms_mobile.face_service import _face_tolerance

		return float(_face_tolerance())
	except Exception:
		return 0.55


def _retention_days():
	return cint(frappe.db.get_default(RETENTION_KEY)) or DEFAULT_RETENTION_DAYS


# ----------------------------------------------------------------------------- capture
def _speed_fields(timings, server_ms, face_ms):
	"""Scan-speed evidence for a punch: stage timings sent by the app (JSON text, whitelisted numeric keys only) plus the server-side milliseconds. Never raises."""
	out = {}
	try:
		data = json.loads(timings) if isinstance(timings, str) and timings else (timings if isinstance(timings, dict) else {})
		for field, key in (("cam_ms", "cam"), ("cap_ms", "cap"), ("gps_wait_ms", "gps"), ("lead_ms", "lead"), ("scan_try", "try")):
			v = data.get(key)
			if isinstance(v, (int, float)) and not isinstance(v, bool):
				out[field] = int(max(0, min(600000, v)))
		if data.get("pw") in (0, 1):
			out["gps_prewarmed"] = int(data["pw"])
	except Exception:
		pass
	for field, v in (("server_ms", server_ms), ("face_ms", face_ms)):
		try:
			if v is not None:
				out[field] = int(max(0, min(600000, float(v))))
		except Exception:
			pass
	return out


def record_punch(checkin, employee, log_type, image_payload, face_result, geo, accuracy, timestamp, device_id=None, timings=None, server_ms=None, face_ms=None):
	"""Store the evidence for a punch that has just been committed. Never raises."""
	try:
		api = _api()
		ua = frappe.get_request_header("User-Agent") or ""
		model, os_ver, browser = _parse_ua(ua)
		server_t = now_datetime()
		try:
			client_t = api._checkin_datetime(timestamp) if timestamp else server_t
		except Exception:
			client_t = server_t
		drift = int(round((client_t - server_t).total_seconds()))
		near = (geo or {}).get("nearest_location") or {}
		live = (face_result or {}).get("liveness") or {}
		ip = (getattr(frappe.local, "request_ip", None) or "").split(",")[0].strip() or None
		live_mode = None
		try:
			from jew_hrms_mobile import liveness_service

			live_mode = liveness_service.get_mode()
		except Exception:
			pass
		row = frappe.get_doc({
			"doctype": DOCTYPE,
			"employee": employee.name,
			"employee_name": employee.employee_name,
			"checkin": checkin.name,
			"log_type": log_type,
			"punch_time": checkin.time,
			"source": "Mobile",
			"server_time": server_t,
			"client_time": client_t,
			"clock_drift_seconds": drift,
			"location_name": (near.get("location_name") or near.get("name") or "").strip() or None,
			"distance_m": flt(near.get("distance_meter")),
			"radius_m": flt(near.get("radius_meter")),
			"gps_accuracy": flt(accuracy),
			"face_distance": flt((face_result or {}).get("distance")),
			"face_threshold": flt((face_result or {}).get("threshold")),
			"liveness_score": flt(live.get("score")) if live else 0,
			"liveness_mode": live_mode,
			"device_id": _clean_device_id(device_id),
			"device_model": model,
			"os_version": os_ver,
			"browser": browser,
			"ip_address": ip,
			"user_agent": ua[:500] or None,
			**_speed_fields(timings, server_ms, face_ms),
		})
		row.insert(ignore_permissions=True)
		jpg = _photo_jpeg(image_payload, _stamp_info(employee, log_type, checkin, near, accuracy))
		if jpg:
			f = save_file("punch-%s.jpg" % row.name, jpg, DOCTYPE, row.name, is_private=1)
			frappe.db.set_value(DOCTYPE, row.name, "punch_photo", f.file_url, update_modified=False)
		frappe.db.commit()
		return row.name
	except Exception:
		try:
			frappe.db.rollback()
		except Exception:
			pass
		frappe.log_error(frappe.get_traceback(), "JEW HRMS punch audit record failed")
		return None


# ----------------------------------------------------------------------------- reading
def _resolve_range(rng, from_date, to_date):
	t = getdate(today())
	if rng == "today":
		return t, t
	if rng == "yesterday":
		y = getdate(add_days(t, -1))
		return y, y
	if rng == "30d":
		return getdate(add_days(t, -29)), t
	if rng == "month":
		return t.replace(day=1), t
	if rng == "custom" and from_date and to_date:
		f, e = getdate(from_date), getdate(to_date)
		if f > e:
			f, e = e, f
		max_range = cint(_hr_live("a.range", MAX_RANGE_DAYS)) or MAX_RANGE_DAYS
		if (e - f).days > max_range:
			f = getdate(add_days(e, -max_range))
		return f, e
	return getdate(add_days(t, -6)), t    # "7d" / default


def _fetch_rows(from_date, to_date):
	"""Employee Checkin LEFT JOIN JEW Punch Audit for [from_date, to_date] inclusive, enriched with place data."""
	rows = frappe.db.sql(
		"""
		select c.name as checkin, c.employee, c.employee_name, c.log_type, c.time, c.device_id as c_device, c.owner as c_owner,
		       c.latitude, c.longitude, e.department, e.designation,
		       a.name as audit, a.source as a_source, a.location_name, a.distance_m, a.radius_m, a.gps_accuracy,
		       a.face_distance, a.face_threshold, a.liveness_score, a.liveness_mode,
		       a.device_id, a.device_model, a.os_version, a.browser, a.ip_address,
		       a.clock_drift_seconds, a.punch_photo, a.reviewed, a.review_note, a.reviewed_by, a.reviewed_on
		from `tabEmployee Checkin` c
		left join `tabJEW Punch Audit` a on a.checkin = c.name
		left join `tabEmployee` e on e.name = c.employee
		where c.time >= %(f)s and c.time < %(t)s
		  and e.status = 'Active'   -- 16 Dec 2026: Inactive / Left employees are not shown on the Punch audit page
		order by c.time desc
		""",
		{"f": "%s 00:00:00" % from_date, "t": "%s 00:00:00" % add_days(to_date, 1)},
		as_dict=True,
	)
	api = _api()
	seen, out, loc_cache = set(), [], {}

	def locs_for(emp):
		if emp not in loc_cache:
			try:
				loc_cache[emp] = api._assigned_locations(emp) or []
			except Exception:
				loc_cache[emp] = []
		return loc_cache[emp]

	sc = _scope()
	for r in rows:
		if sc is not None and r.employee not in sc:
			continue
		if r.checkin in seen:
			continue
		seen.add(r.checkin)
		has_audit = bool(r.audit)
		src = r.a_source if has_audit and r.a_source else _source_of(r.c_device)
		loc, dist, radius = (r.location_name or None), (flt(r.distance_m) if has_audit else None), (flt(r.radius_m) if has_audit else None)
		if has_audit and not loc:
			dist = radius = None
		if not has_audit and src != "HR Manual" and flt(r.latitude) and flt(r.longitude):
			best = None
			for l in locs_for(r.employee):
				try:
					d = api._haversine_m(flt(r.latitude), flt(r.longitude), flt(l.latitude), flt(l.longitude))
				except Exception:
					continue
				if best is None or d < best[1]:
					best = (str(l.location_name or "").strip(), d, flt(l.radius_meter))
			if best:
				loc, dist, radius = best[0], round(best[1], 1), best[2]
		t = get_datetime(r.time)
		out.append({
			"id": r.checkin, "audit": r.audit, "employee": r.employee, "name": r.employee_name, "dept": r.department or "", "desig": r.designation or "",
			"date": t.strftime("%Y-%m-%d"), "t": t.hour * 60 + t.minute, "sec": t.second, "type": r.log_type,
			"source": src, "added_by": (r.c_owner if src == "HR Manual" else None),
			"loc": loc, "dist": dist, "radius": radius, "acc": (flt(r.gps_accuracy) or None) if has_audit else None,
			"face": (flt(r.face_distance) or None) if has_audit else None, "live": (flt(r.liveness_score) or None) if has_audit else None,
			"live_mode": r.liveness_mode if has_audit else None,
			"dev": r.device_id if has_audit else None, "model": r.device_model if has_audit else None,
			"os": r.os_version if has_audit else None, "browser": r.browser if has_audit else None,
			"ip": r.ip_address if has_audit else None,
			"drift": int(r.clock_drift_seconds or 0) if has_audit else None,
			"photo": bool(r.punch_photo), "reviewed": bool(r.reviewed), "note": r.review_note or "",
			"lat": flt(r.latitude) or None, "lon": flt(r.longitude) or None,
		})
	return out


def _primary_devices():
	"""employee -> the device they normally punch from (most used in the last PRIMARY_DEVICE_DAYS), once they
	have at least PRIMARY_MIN_ROWS captured punches. Used for the "New device" flag."""
	rows = frappe.db.sql(
		"""select employee, device_id, count(*) n from `tabJEW Punch Audit`
		where device_id is not null and device_id <> '' and punch_time >= %s group by employee, device_id""",
		add_days(today(), -(cint(_hr_live("a.newdev", PRIMARY_DEVICE_DAYS)) or PRIMARY_DEVICE_DAYS)),
		as_dict=True,
	)
	per = defaultdict(list)
	for r in rows:
		per[r.employee].append((r.n, r.device_id))
	out = {}
	for emp, lst in per.items():
		if sum(n for n, _d in lst) >= PRIMARY_MIN_ROWS:
			out[emp] = max(lst)[1]
	return out


def _compute_flags(rows):
	"""checkin id -> list of {k, ...} for every row in `rows` (rows must be newest-first)."""
	flags = defaultdict(list)
	shared = defaultdict(set)
	for r in rows:
		if r["dev"] and r["source"] == "Mobile":
			shared[(r["date"], r["dev"])].add(r["employee"])
	primary = _primary_devices()
	cutoff = str(add_days(today(), -PATTERN_DAYS))
	flat, centre = set(), set()
	by_emp = defaultdict(list)
	for r in rows:
		if r["date"] >= cutoff:
			by_emp[r["employee"]].append(r)
	for _emp, lst in by_emp.items():
		faces = [r for r in lst if r["face"]][:PATTERN_WINDOW]
		if len(faces) == PATTERN_WINDOW and statistics.pstdev([r["face"] for r in faces]) < FLAT_SD:
			flat.update(r["id"] for r in faces)
		pts = [r for r in lst if r["source"] == "Mobile" and r["dist"] is not None][:PATTERN_WINDOW]
		if len(pts) == PATTERN_WINDOW and statistics.median([r["dist"] for r in pts]) < flt(_hr_live("a.centre", CENTRE_METRES)):
			centre.update(r["id"] for r in pts)
	# Fake GPS: the exact same point (7 decimals) on two different days. Tiny accuracy = MOCK (fake-location app), else SAMEPT.
	# Too fast: two punches of one employee further apart than a.speed km/h allows (more than 5 km apart).
	pt_days = defaultdict(set)
	for r in rows:
		if r["lat"] and r["lon"] and r["source"] == "Mobile":
			pt_days[(r["employee"], round(r["lat"], 7), round(r["lon"], 7))].add(r["date"])
	mock_acc, speed = flt(_hr_live("a.mock_acc", 3)) or 3, flt(_hr_live("a.speed", 150)) or 150
	travel, api = {}, _api()
	screen_min = flt(_hr_live("a.screen_score", 0))
	seq = defaultdict(list)
	for r in rows:
		if r["lat"] and r["lon"] and r["source"] != "HR Manual":
			seq[r["employee"]].append(r)
	for _emp, lst in seq.items():
		lst = sorted(lst, key=lambda x: (x["date"], x["t"], x["sec"]))
		for a, b in zip(lst, lst[1:]):
			try:
				km = api._haversine_m(a["lat"], a["lon"], b["lat"], b["lon"]) / 1000.0
			except Exception:
				continue
			mins = (getdate(b["date"]) - getdate(a["date"])).days * 1440 + (b["t"] - a["t"]) + (b["sec"] - a["sec"]) / 60.0
			if km > 5 and km / max(mins / 60.0, 1 / 60.0) > speed:
				travel[b["id"]] = {"k": "TRAVEL", "km": round(km, 1), "min": int(round(mins)), "sev": 3}
	for r in rows:
		f = flags[r["id"]]
		if r["source"] == "HR Manual":
			f.append({"k": "MANUAL", "sev": 0})
			continue
		s = shared.get((r["date"], r["dev"])) if r["dev"] and r["source"] == "Mobile" else None
		if s and len(s) > 1:
			f.append({"k": "SHARED", "n": len(s), "sev": 3})
		if r["dev"] and primary.get(r["employee"]) and r["dev"] != primary[r["employee"]]:
			f.append({"k": "NEWDEV", "sev": 2})
		if r["drift"] is not None and abs(r["drift"]) >= DRIFT_SECONDS:
			f.append({"k": "DRIFT", "v": r["drift"], "sev": 3 if abs(r["drift"]) >= DRIFT_HIGH_SECONDS else 2})
		if r["id"] in flat:
			f.append({"k": "FLAT", "sev": 2})
		if r["id"] in centre:
			f.append({"k": "CENTRE", "sev": 2})
		if r["lat"] and r["lon"] and r["source"] == "Mobile" and len(pt_days.get((r["employee"], round(r["lat"], 7), round(r["lon"], 7)), ())) > 1:
			f.append({"k": "MOCK", "sev": 3} if (r["acc"] is not None and r["acc"] <= mock_acc) else {"k": "SAMEPT", "sev": 2})
		if r["id"] in travel:
			f.append(travel[r["id"]])
		# photo / video on a screen: the live scan's face score (MiniFASNet) is low. Real faces score above ~1.
		if r.get("live") is not None and r["live"] < screen_min:
			f.append({"k": "SCREEN", "v": round(r["live"], 2), "sev": 3 if r["live"] < screen_min - 1 else 2})
	return flags


def _punch_rows(rng, from_date, to_date):
	f, t = _resolve_range(rng, from_date, to_date)
	wide_from = min(f, getdate(add_days(today(), -PATTERN_DAYS)))
	rows = _fetch_rows(wide_from, t)
	flags = _compute_flags(rows)
	lo = str(f)
	out = []
	for r in rows:
		if r["date"] < lo:
			continue
		r["flags"] = flags.get(r["id"], [])
		r["flagged"] = any(x.get("sev", 0) >= 2 for x in r["flags"])
		out.append(r)
	return f, t, out


def _emp_location_map():
	"""employee -> sorted names of the active locations assigned to them (only employees the viewer may see).
	Feeds the Location filter on the employee-based tabs (Not punched, Exceptions, Attendance report, Leave)."""
	sc = _scope()
	if sc is not None and not sc:
		return {}
	rows = frappe.db.sql(
		"""select a.employee, trim(l.location_name) as loc from `tabJEW Employee Location Assignment` a
		join `tabJEW Attendance Location` l on l.name = a.location
		join `tabEmployee` e on e.name = a.employee and e.status = 'Active'
		where a.is_active = 1 and l.is_active = 1 and ifnull(trim(l.location_name), '') != ''""",
		as_dict=True,
	)
	out = defaultdict(set)
	for r in rows:
		if sc is None or r.employee in sc:
			out[r.employee].add(r.loc)
	return {k: sorted(v) for k, v in out.items()}


def _location_options(emp_locs):
	"""Names offered by the page's searchable Location filter: every active attendance location for HR / Admin,
	only the team's sites for a Dept Head. The page adds any location seen on a punch in the range."""
	if _scope() is None:
		names = {r[0] for r in frappe.db.sql(
			"select distinct trim(location_name) from `tabJEW Attendance Location` where is_active = 1 and ifnull(trim(location_name), '') != ''")}
	else:
		names = {n for v in emp_locs.values() for n in v}
	return sorted((n for n in names if n), key=lambda s: s.lower())


def _emps_at_location(loc):
	"""Employee ids (in the viewer's scope) with an active assignment to the location named `loc`."""
	return {e for e, v in _emp_location_map().items() if loc in v}


def _emp_project_map():
	"""active employee -> title of their Project (Employee.custom_project), only employees the viewer may see.
	Feeds the page's Project filter on every tab."""
	if not frappe.get_meta("Employee").has_field("custom_project"):
		return {}
	sc = _scope()
	if sc is not None and not sc:
		return {}
	rows = frappe.db.sql(
		"""select e.name as emp, coalesce(nullif(trim(p.project_name), ''), p.name) as proj from `tabEmployee` e
		join `tabProject` p on p.name = e.custom_project where e.status = 'Active'""",
		as_dict=True,
	)
	return {r.emp: r.proj for r in rows if sc is None or r.emp in sc}


def _emps_in_project(proj):
	"""Employee ids (in the viewer's scope) whose Project title is `proj`."""
	return {e for e, p in _emp_project_map().items() if p == proj}


def _emp_filter_sets(fl):
	"""(location set, project set) for the employee-based exports; None = that filter is off."""
	at = _emps_at_location(fl["loc"]) if fl.get("loc") else None
	pj = _emps_in_project(fl["proj"]) if fl.get("proj") else None
	return at, pj


@frappe.whitelist()
def get_punch_audit(range=None, from_date=None, to_date=None):
	"""All punches in the range with their evidence + computed flags. The page filters client-side."""
	_require_access()
	f, t, rows = _punch_rows(range, from_date, to_date)
	emp_locs = _emp_location_map()
	emp_proj = _emp_project_map()
	since = frappe.db.sql("select min(punch_time) from `tabJEW Punch Audit`")[0][0]
	try:
		from jew_hrms_mobile import liveness_service

		live_mode = liveness_service.get_mode()
	except Exception:
		live_mode = "off"
	return {
		"punches": rows,
		"viewer": _viewer(),
		"range": {"from": str(f), "to": str(t)},
		"generated_at": str(now_datetime()),
		"face_limit": _face_limit(),
		"retention_days": _retention_days(),
		"liveness_mode": live_mode,
		"live_check": _live_check_rights() is not False,
		"capture_since": str(get_datetime(since).date()) if since else None,
		"emp_locs": emp_locs,
		"locations": _location_options(emp_locs),
		"emp_proj": emp_proj,
		"projects": sorted(set(emp_proj.values()), key=lambda s: s.lower()),
	}


@frappe.whitelist()
def get_punch_detail(checkin=None):
	"""Extra detail for the drawer: map geometry, device history, registered-face availability."""
	_require_access()
	c = frappe.db.get_value("Employee Checkin", checkin, ["name", "employee", "time", "latitude", "longitude"], as_dict=True)
	if not c:
		frappe.throw(_("Punch not found"), frappe.DoesNotExistError)
	_check_scope(c.employee)
	a = frappe.db.get_value(DOCTYPE, {"checkin": checkin}, ["name", "location_name", "device_id", "reviewed_by", "reviewed_on"], as_dict=True)
	out = {"checkin": checkin, "audit": a.name if a else None, "angle": None, "centre": None,
	       "device_history": [], "primary_device": None, "registered_face": False,
	       "reviewed_by": a.reviewed_by if a else None, "reviewed_on": str(a.reviewed_on) if a and a.reviewed_on else None}
	loc_name = (a.location_name if a else None)
	centre = None
	if loc_name:
		centre = frappe.db.get_value("JEW Attendance Location", {"location_name": ["like", loc_name.strip() + "%"], "is_active": 1}, ["latitude", "longitude"], as_dict=True)
	if centre and flt(c.latitude) and flt(c.longitude):
		lat0, lon0 = flt(centre.latitude), flt(centre.longitude)
		dx = (flt(c.longitude) - lon0) * math.cos(math.radians(lat0))
		dy = flt(c.latitude) - lat0
		out["angle"] = math.atan2(-dy, dx)
		out["centre"] = {"lat": lat0, "lon": lon0}
	if a and a.device_id:
		since = add_days(today(), -30)
		hist = frappe.db.sql(
			"""select employee, employee_name, count(*) n, max(punch_time) last from `tabJEW Punch Audit`
			where device_id = %s and punch_time >= %s group by employee, employee_name order by n desc""",
			(a.device_id, since), as_dict=True,
		)
		hist = [h for h in hist if _in_scope(h.employee)]
		primary = _primary_devices()
		out["device_history"] = [{"employee": h.employee, "name": h.employee_name, "n": h.n, "last": str(get_datetime(h.last).date()),
		                          "usual": primary.get(h.employee) == a.device_id} for h in hist]
	out["primary_device"] = _primary_devices().get(c.employee)
	out["registered_face"] = bool(frappe.db.get_value("JEW Employee Face", {"employee": c.employee, "is_active": 1, "face_image": ["is", "set"]}, "name"))
	return out


def _read_private_file(url):
	if not url:
		return None
	path = os.path.realpath(frappe.get_site_path(*[p for p in str(url).split("/") if p]))
	base = os.path.realpath(frappe.get_site_path())
	if not path.startswith(base + os.sep) or not os.path.isfile(path):
		return None
	with open(path, "rb") as fh:
		return fh.read()


@frappe.whitelist()
def get_punch_photo(name=None, kind="punch", employee=None):
	"""The punch photo (JEW Punch Audit row) or the employee's registered face, as an image response."""
	_require_access()
	_who = (employee if kind == "face" and employee else None) or (frappe.db.get_value(DOCTYPE, name, "employee") if name else None)
	if _who:
		_check_scope(_who)
	if kind == "face":
		emp = employee or (frappe.db.get_value(DOCTYPE, name, "employee") if name else None)
		url = frappe.db.get_value("JEW Employee Face", {"employee": emp, "is_active": 1}, "face_image") if emp else None
	else:
		url = frappe.db.get_value(DOCTYPE, name, "punch_photo") if name else None
	content = _read_private_file(url)
	if not content:
		frappe.throw(_("Photo not available"), frappe.DoesNotExistError)
	frappe.local.response.filename = "punch.jpg"
	frappe.local.response.filecontent = content
	frappe.local.response.type = "binary"


@frappe.whitelist()
def review_punch(checkin=None, reviewed=1, note=None):
	"""Mark a punch reviewed (or undo) and/or save an HR note. Creates a minimal audit row for older punches."""
	_require_access()
	c = frappe.db.get_value("Employee Checkin", checkin, ["name", "employee", "employee_name", "log_type", "time", "device_id"], as_dict=True)
	if not c:
		frappe.throw(_("Punch not found"), frappe.DoesNotExistError)
	_check_scope(c.employee)
	name = frappe.db.get_value(DOCTYPE, {"checkin": checkin}, "name")
	if name:
		doc = frappe.get_doc(DOCTYPE, name)
	else:
		doc = frappe.get_doc({"doctype": DOCTYPE, "employee": c.employee, "employee_name": c.employee_name, "checkin": c.name,
		                      "log_type": c.log_type, "punch_time": c.time, "source": _source_of(c.device_id)})
		doc.insert(ignore_permissions=True)
	doc.reviewed = 1 if cint(reviewed) else 0
	doc.reviewed_by = frappe.session.user if doc.reviewed else None
	doc.reviewed_on = now_datetime() if doc.reviewed else None
	if note is not None:
		doc.review_note = (note or "")[:1000] or None
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return {"audit": doc.name, "reviewed": bool(doc.reviewed), "note": doc.review_note or ""}


@frappe.whitelist()
def get_settings():
	_require_access()
	return {"retention_days": _retention_days(), "choices": list(RETENTION_CHOICES)}


@frappe.whitelist()
def save_settings(retention_days=None):
	_require_access()
	if _scope() is not None:
		frappe.throw(_("Only HR / Admin can change the punch audit settings."), frappe.PermissionError)
	days = cint(retention_days)
	if days not in RETENTION_CHOICES:
		frappe.throw(_("Retention must be one of: {0}").format(", ".join(str(x) for x in RETENTION_CHOICES)))
	frappe.db.set_default(RETENTION_KEY, str(days))
	frappe.db.commit()
	return {"retention_days": days}


# ----------------------------------------------------------------------------- filters + export
FLAG_TEXT = {"SHARED": "Shared device", "NEWDEV": "New device", "DRIFT": "Clock drift", "FLAT": "Flat face score",
             "CENTRE": "GPS at centre", "MANUAL": "HR manual", "MOCK": "Mock GPS", "SAMEPT": "Same GPS point", "TRAVEL": "Too fast travel",
             "SCREEN": "Photo / screen suspect"}


def _apply_filters(rows, f):
	f = f or {}
	q = str(f.get("q") or "").strip().lower()
	dv = str(f.get("dev") or "").strip().lower()
	kpi = f.get("kpi")
	in_proj = _emps_in_project(f["proj"]) if f.get("proj") else None
	out = []
	for r in rows:
		if q and not (q in str(r["name"] or "").lower() or q in str(r["employee"] or "").lower()):
			continue
		if f.get("dept") and r["dept"] != f["dept"]:
			continue
		if f.get("loc") and (r["loc"] or "") != f["loc"]:
			continue
		if in_proj is not None and r["employee"] not in in_proj:
			continue
		if f.get("type") and r["type"] != f["type"]:
			continue
		if f.get("src") and r["source"] != f["src"]:
			continue
		if dv and not (dv in str(r["dev"] or "").lower() or dv in str(r["ip"] or "").lower()):
			continue
		if (f.get("only_flag") or kpi == "flag") and not r["flagged"]:
			continue
		if f.get("only_photo") and not r["photo"]:
			continue
		if kpi == "shared" and not any(x["k"] == "SHARED" for x in r["flags"]):
			continue
		if kpi == "drift" and not any(x["k"] == "DRIFT" for x in r["flags"]):
			continue
		if f.get("flag") and f["flag"] != "all" and not any(x["k"] == f["flag"] for x in r["flags"]):
			continue
		out.append(r)
	return out


def _flag_label(x):
	if x["k"] == "SHARED":
		return "Shared device (%s employees)" % x.get("n")
	if x["k"] == "DRIFT":
		return "Clock %+d min" % round(x["v"] / 60)
	if x["k"] == "TRAVEL":
		return "Too fast travel (%s km in %s min)" % (x.get("km"), x.get("min"))
	return FLAG_TEXT.get(x["k"], x["k"])


@frappe.whitelist()
def export_punch_audit(range=None, from_date=None, to_date=None, filters=None):
	_require_access()
	f, t, rows = _punch_rows(range, from_date, to_date)
	try:
		flt_args = json.loads(filters) if filters else {}
	except Exception:
		flt_args = {}
	rows = _apply_filters(rows, flt_args)
	data = [["Date", "Time", "Employee ID", "Employee", "Department", "Punch", "Source", "Added by", "Location", "Distance (m)", "Radius (m)",
	         "Face distance", "Device ID", "Device model", "OS", "Browser", "IP address", "Clock drift (s)", "Flags", "Reviewed", "HR note", "Photo link"]]
	for r in rows:
		data.append([
			r["date"], "%02d:%02d:%02d" % (r["t"] // 60, r["t"] % 60, r["sec"]), r["employee"], r["name"], r["dept"], r["type"], r["source"], r["added_by"] or "",
			r["loc"] or "", r["dist"] if r["dist"] is not None else "", r["radius"] if r["radius"] is not None else "",
			r["face"] if r["face"] is not None else "", r["dev"] or "", r["model"] or "", r["os"] or "", r["browser"] or "", r["ip"] or "",
			r["drift"] if r["drift"] is not None else "", ", ".join(_flag_label(x) for x in r["flags"]), "Yes" if r["reviewed"] else "", r["note"],
			(get_url() + "/api/method/jew_hrms_mobile.punch_audit.get_punch_photo?name=%s&kind=punch" % r["audit"]) if r["photo"] and r["audit"] else "",
		])
	data, widths, _fz = _add_post_project(data, [11, 9, 14, 24, 18, 7, 11, 22, 18, 11, 10, 11, 14, 20, 12, 18, 16, 11, 34, 9, 30, 60])
	xlsx = make_xlsx(data, "Punch audit", column_widths=widths, header_index=0)
	provide_binary_file("Punch audit %s to %s" % (f, t), "xlsx", xlsx.getvalue())


# ----------------------------------------------------------------------------- retention
def purge_old_photos(limit=500):
	"""Delete punch photos older than the retention period (keeps the audit rows). Safe to call daily."""
	try:
		cutoff = add_days(now_datetime(), -_retention_days())
		rows = frappe.get_all(DOCTYPE, filters={"punch_photo": ["is", "set"], "punch_time": ["<", cutoff]},
		                      fields=["name", "punch_photo"], limit_page_length=limit)
		n = 0
		for r in rows:
			for fname in frappe.get_all("File", filters={"file_url": r.punch_photo, "attached_to_doctype": DOCTYPE, "attached_to_name": r.name}, pluck="name"):
				frappe.delete_doc("File", fname, force=1, ignore_permissions=True)
			frappe.db.set_value(DOCTYPE, r.name, "punch_photo", None, update_modified=False)
			n += 1
		if n:
			frappe.db.commit()
		return n
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS punch audit purge failed")
		return 0


def daily_purge(batch=500, max_batches=40):
	"""Scheduler entry for the daily "delete old punch photos" job (hooks.py `daily` + its own Scheduled Job Type).
	Runs purge_old_photos in batches until nothing is left to delete, so lowering the retention days clears the whole
	backlog in one run instead of 500 a day. Returns how many photos were deleted."""
	total = 0
	for _ in range(max_batches):
		deleted = purge_old_photos(batch)
		total += deleted
		if deleted < batch:
			break
	return total


# ----------------------------------------------------------------------------- not punched
NP_MARKED_STATUSES = ("Present", "Work From Home", "Half Day")


def _days_between(f, t):
	out, d, end = [], getdate(f), getdate(t)
	while d <= end:
		out.append(d)
		d = getdate(add_days(d, 1))
	return out


def _take(rem, days):
	"""Remove `days` from the not-yet-accounted-for set `rem`; return how many it actually covered."""
	hit = rem & days
	rem.difference_update(hit)
	return len(hit)


def _not_punched_rows(f, t):
	"""Active employees with NO Employee Checkin in [f, t], each with a note on why: approved leave, on duty / WFH,
	HR-marked attendance, holiday, or marked absent. `covered` = every day of the range is accounted for by leave /
	duty / HR-marked attendance / holiday, so nobody needs chasing. Read-only."""
	days = _days_between(f, t)
	day_set = set(days)
	arg = {"f": "%s 00:00:00" % f, "t": str(t), "t1": "%s 00:00:00" % add_days(t, 1), "d0": str(f)}
	emps = frappe.db.sql(
		"""
		select e.name, e.employee_name, e.department, e.designation, e.company, e.holiday_list, e.date_of_joining,
		       ifnull(e.user_id, '') as user_id
		from `tabEmployee` e
		where e.status = 'Active'
		  and (e.date_of_joining is null or e.date_of_joining <= %(t)s)
		  and not exists (select 1 from `tabEmployee Checkin` c where c.employee = e.name and c.time >= %(f)s and c.time < %(t1)s)
		order by e.employee_name
		""",
		arg, as_dict=True,
	)
	sc = _scope()
	if sc is None:
		active_total = cint(frappe.db.count("Employee", {"status": "Active"}))
	else:
		emps = [e for e in emps if e.name in sc]
		active_total = cint(frappe.db.count("Employee", {"status": "Active", "name": ["in", list(sc)]})) if sc else 0
	out = {"days": len(days), "employees": [], "active_total": active_total}
	if not emps:
		return out
	arg["n"] = tuple(e.name for e in emps)
	today_d = getdate(today())

	last = {}
	for r in frappe.db.sql("select employee, max(time) from `tabEmployee Checkin` where employee in %(n)s group by employee", arg):
		last[r[0]] = getdate(r[1])

	leave, lhalf, od, marked, absent = (defaultdict(set) for _ in range(5))
	for la in frappe.db.sql(
		"""select employee, from_date, to_date, half_day, half_day_date from `tabLeave Application`
		where docstatus = 1 and status = 'Approved' and employee in %(n)s and from_date <= %(t)s and to_date >= %(d0)s""",
		arg, as_dict=True,
	):
		a, b = getdate(la.from_date), getdate(la.to_date)
		full = set(_days_between(max(a, f), min(b, t)))
		if cint(la.half_day):
			hd = getdate(la.half_day_date) if la.half_day_date else (a if a == b else None)
			if hd and hd in full:       # a half-day leave does not cover the day: the person should still punch
				full.discard(hd)
				lhalf[la.employee].add(hd)
		leave[la.employee] |= full
	for ar in frappe.db.sql(
		"""select employee, from_date, to_date from `tabAttendance Request`
		where docstatus = 1 and employee in %(n)s and from_date <= %(t)s and to_date >= %(d0)s""",
		arg, as_dict=True,
	):
		od[ar.employee] |= set(_days_between(max(getdate(ar.from_date), f), min(getdate(ar.to_date), t)))
	for a in frappe.db.sql(
		"""select employee, attendance_date, status from `tabAttendance`
		where docstatus = 1 and employee in %(n)s and attendance_date between %(d0)s and %(t)s""",
		arg, as_dict=True,
	):
		d = getdate(a.attendance_date)
		if a.status == "On Leave":
			leave[a.employee].add(d)
		elif a.status in NP_MARKED_STATUSES:
			marked[a.employee].add(d)
		elif a.status == "Absent":
			absent[a.employee].add(d)

	hol = defaultdict(set)
	for h in frappe.db.sql("select parent, holiday_date from `tabHoliday` where parenttype = 'Holiday List' and holiday_date between %s and %s", (str(f), str(t))):
		hol[h[0]].add(getdate(h[1]))
	company_hl = dict(frappe.db.sql("select name, default_holiday_list from `tabCompany`"))

	# 18 Dec 2026: requests that are not approved yet (leave / On Duty waiting for approval) and Late Coming / Early Going
	# requests (any state but Cancelled / Rejected). Shown on the row; "Hide leave, duty, requests and holidays" hides
	# these people too (with an approved half-day leave). They stay in the Not punched count.
	lpend, odpend, lereq = (defaultdict(set) for _ in range(3))
	for la in frappe.db.sql(
		"""select employee, from_date, to_date from `tabLeave Application`
		where docstatus = 0 and status not in ('Cancelled', 'Rejected') and employee in %(n)s and from_date <= %(t)s and to_date >= %(d0)s""",
		arg, as_dict=True,
	):
		lpend[la.employee] |= set(_days_between(max(getdate(la.from_date), f), min(getdate(la.to_date), t)))
	for ar in frappe.db.sql(
		"""select employee, from_date, to_date from `tabAttendance Request`
		where docstatus = 0 and ifnull(jew_od_status, '') <> 'Rejected' and employee in %(n)s and from_date <= %(t)s and to_date >= %(d0)s"""
		if frappe.db.has_column("Attendance Request", "jew_od_status") else
		"""select employee, from_date, to_date from `tabAttendance Request`
		where docstatus = 0 and employee in %(n)s and from_date <= %(t)s and to_date >= %(d0)s""",
		arg, as_dict=True,
	):
		odpend[ar.employee] |= set(_days_between(max(getdate(ar.from_date), f), min(getdate(ar.to_date), t)))
	if frappe.db.exists("DocType", "JEW Late Early Application"):
		for le in frappe.db.sql(
			"""select employee, application_date from `tabJEW Late Early Application`
			where status not in ('Cancelled', 'Rejected') and employee in %(n)s and application_date between %(d0)s and %(t)s""",
			arg, as_dict=True,
		):
			lereq[le.employee].add(getdate(le.application_date))

	for e in emps:
		rem = set(day_set)
		if e.date_of_joining:
			rem.difference_update({d for d in rem if d < getdate(e.date_of_joining)})
		n_leave = _take(rem, leave[e.name])
		n_od = _take(rem, od[e.name])
		n_marked = _take(rem, marked[e.name])
		n_hol = _take(rem, hol.get(e.holiday_list or company_hl.get(e.company), set()))
		ld = last.get(e.name)
		out["employees"].append({
			"id": e.name, "name": str(e.employee_name or e.name).strip(), "dept": e.department or "", "desig": e.designation or "", "company": e.company or "",
			"login": 1 if e.user_id else 0, "last": str(ld) if ld else None, "ago": (today_d - ld).days if ld else None,
			"leave": n_leave, "half": len(lhalf[e.name] & day_set), "od": n_od, "marked": n_marked, "hol": n_hol,
			"absent": len(absent[e.name] & day_set), "covered": 0 if rem else 1,
			"lp": len(lpend[e.name] & day_set), "odp": len(odpend[e.name] & day_set), "le": len(lereq[e.name] & day_set),
		})
		r = out["employees"][-1]
		r["req"] = 1 if (r["lp"] or r["odp"] or r["le"] or r["half"]) else 0
	# face / location / mobile for the WhatsApp button and the tags under the name
	info = _setup_info([e["id"] for e in out["employees"]])
	for e in out["employees"]:
		e.update(info.get(e["id"]) or {})
	return out


@frappe.whitelist()
def get_not_punched(range=None, from_date=None, to_date=None):
	"""Active employees with no punch at all in the range (e.g. range=today: who has not punched yet today)."""
	_require_access()
	f, t = _resolve_range(range, from_date, to_date)
	res = _not_punched_rows(f, t)
	res.update({"range": {"from": str(f), "to": str(t)}, "generated_at": str(now_datetime())})
	return res


def _np_filter(rows, f):
	f = f or {}
	q = str(f.get("q") or "").strip().lower()
	at, pj = _emp_filter_sets(f)
	out = []
	for r in rows:
		if q and not (q in str(r["name"] or "").lower() or q in str(r["id"] or "").lower()):
			continue
		if f.get("dept") and r["dept"] != f["dept"]:
			continue
		if at is not None and r["id"] not in at:
			continue
		if pj is not None and r["id"] not in pj:
			continue
		if cint(f.get("only_login")) and not r["login"]:
			continue
		if cint(f.get("hide_covered")) and (r["covered"] or r.get("req")):
			continue
		out.append(r)
	return out


@frappe.whitelist()
def export_not_punched(range=None, from_date=None, to_date=None, filters=None):
	_require_access()
	f, t = _resolve_range(range, from_date, to_date)
	try:
		flt_args = json.loads(filters) if filters else {}
	except Exception:
		flt_args = {}
	rows = _np_filter(_not_punched_rows(f, t)["employees"], flt_args)
	rows.sort(key=lambda r: (r["covered"], r["dept"] or "~", str(r["name"]).lower()))
	data = [["Employee ID", "Employee", "Department", "Designation", "Company", "App login", "Last punch", "Days since last punch",
	         "Leave days", "On duty days", "Attendance marked days", "Holiday days", "Marked absent days", "Status"]]
	for r in rows:
		data.append([
			r["id"], r["name"], r["dept"], r["desig"], r["company"], "Yes" if r["login"] else "No", r["last"] or "Never punched",
			r["ago"] if r["ago"] is not None else "", r["leave"] or "", r["od"] or "", r["marked"] or "", r["hol"] or "", r["absent"] or "",
			"Accounted for (leave / duty / marked / holiday)" if r["covered"] else
			("No punch - leave / duty / late request waiting" if r.get("req") else "No punch"),
		])
	data, widths, _fz = _add_post_project(data, [14, 26, 20, 22, 22, 10, 14, 12, 10, 12, 14, 12, 14, 36])
	xlsx = make_xlsx(data, "Not punched", column_widths=widths, header_index=0)
	provide_binary_file("Not punched %s to %s" % (f, t), "xlsx", xlsx.getvalue())


# ----------------------------------------------------------------------------- exceptions (late / early / regularization / on duty / leave, employee-wise and day by day)
EX_REG_ISSUES = ("Missing Mark In", "Missing Mark Out", "Missing Mark In & Out", "Short Hours")
LEAVE_STAGE = {"Pending Department Head Approval": "Waiting for Dept Head", "Pending MD Approval": "Waiting for MD", "Pending HR Approval": "Waiting for HR"}
LE_STAGE = {"Pending": "Waiting for Dept Head", "Pending HR": "Waiting for HR"}
OD_STAGE = {"Pending": "Pending approval", "Pending Dept Head": "Waiting for Dept Head"}
MANUAL_DEVICES = ("", "Manual (HR)")


def _hhmm(dt):
	return get_datetime(dt).strftime("%H:%M") if dt else None


def _tstr(v):
	"""Time / timedelta -> 'HH:MM'."""
	try:
		p = str(v).split(":")
		return "%02d:%02d" % (int(p[0]), int(p[1]))
	except Exception:
		return ""


def _exceptions(f, t):
	"""Everything HR needs about attendance exceptions in [f, t], read-only: per employee counters + one small cell per day
	(status code, IN/OUT, late/early by punch time and whether the system counted it, leave / late-early / on-duty /
	regularization items with their approval stage) + the list of items still waiting for an approval."""
	from datetime import datetime, time as dtime

	api = _api()
	days = _days_between(f, t)
	today_d = getdate(today())
	arg = {"f": "%s 00:00:00" % f, "t1": "%s 00:00:00" % add_days(t, 1), "d0": str(f), "d1": str(t)}
	cells = defaultdict(dict)          # emp -> {date: cell}
	pend_names = defaultdict(set)
	pending = []

	def cell(emp, d):
		return cells[emp].setdefault(str(d), {})

	def age(creation):
		return max(0, (today_d - getdate(creation)).days) if creation else 0

	def add_pending(emp, kind, what, frm, to, stage, creation, name):
		if name in pend_names[emp]:
			return
		pend_names[emp].add(name)
		pending.append({"emp": emp, "kind": kind, "what": what, "from": str(frm), "to": str(to), "stage": stage, "age": age(creation), "name": name})

	def short(s):
		return str(s or "").replace("Department Head", "Dept Head")

	punches = defaultdict(lambda: defaultdict(list))
	for p in frappe.db.sql("select employee, log_type, time, ifnull(device_id, '') as dev from `tabEmployee Checkin` where time >= %(f)s and time < %(t1)s order by time", arg, as_dict=True):
		punches[p.employee][str(getdate(p.time))].append(p)
	att = {}
	for a in frappe.db.sql("select employee, attendance_date, status from `tabAttendance` where docstatus = 1 and attendance_date between %(d0)s and %(d1)s", arg, as_dict=True):
		att[(a.employee, str(a.attendance_date))] = a.status

	for la in frappe.db.sql(
		"""select name, employee, leave_type, from_date, to_date, half_day, half_day_date, docstatus, status, ifnull(jew_hrms_approval_status, '') as stage,
		          ifnull(jew_cancel_status, '') as cancel, jew_cancel_requested_on as cancel_on, creation
		   from `tabLeave Application` where docstatus < 2 and from_date <= %(d1)s and to_date >= %(d0)s""", arg, as_dict=True):
		if la.docstatus == 1 and la.status == "Rejected":
			k, st = "rej", short(la.stage) or "Rejected"
		elif la.docstatus == 1 and la.status == "Approved":
			k, st = "ok", "Approved"
		elif la.docstatus == 0 and la.status == "Open":
			k, st = "pend", LEAVE_STAGE.get(la.stage, "Pending")
		else:
			continue
		cx = k == "ok" and la.cancel.startswith("Pending")
		a, b = getdate(la.from_date), getdate(la.to_date)
		hd = getdate(la.half_day_date) if cint(la.half_day) and la.half_day_date else (a if cint(la.half_day) and a == b else None)
		for d in _days_between(max(a, f), min(b, t)):
			cell(la.employee, d).setdefault("lv", []).append({"t": la.leave_type, "st": st, "k": k, "h": 1 if hd == d else 0, "cx": 1 if cx else 0, "age": age(la.creation) if k == "pend" else 0})
		if k == "pend":
			add_pending(la.employee, "Leave", la.leave_type + (" (half day)" if hd else ""), a, b, st, la.creation, la.name)
		if cx:
			add_pending(la.employee, "Leave cancellation", la.leave_type, a, b, "Waiting for HR", la.cancel_on or la.creation, la.name + ":cx")

	for le in frappe.db.sql(
		"""select name, employee, application_type, application_date, expected_time, status, ifnull(jew_cancel_status, '') as cancel,
		          jew_cancel_requested_on as cancel_on, creation
		   from `tabJEW Late Early Application` where application_date between %(d0)s and %(d1)s and status <> 'Cancelled'""", arg, as_dict=True):
		k = "ok" if le.status == "Approved" else "rej" if le.status == "Rejected" else "pend"
		st = "Approved" if k == "ok" else "Rejected" if k == "rej" else LE_STAGE.get(le.status, "Pending")
		cx = le.cancel.startswith("Pending")
		x = _tstr(le.expected_time) if le.expected_time else ""
		cell(le.employee, le.application_date).setdefault("le", []).append({"t": le.application_type, "x": x, "st": st, "k": k, "cx": 1 if cx else 0, "age": age(le.creation) if k == "pend" else 0})
		what = "%s%s" % (le.application_type, " " + x if x else "")
		if k == "pend":
			add_pending(le.employee, "Late/Early", what, le.application_date, le.application_date, st, le.creation, le.name)
		if cx:
			add_pending(le.employee, "Late/Early cancellation", what, le.application_date, le.application_date, "Waiting for HR", le.cancel_on or le.creation, le.name + ":cx")

	for ar in frappe.db.sql(
		"""select name, employee, from_date, to_date, reason, docstatus, ifnull(jew_od_status, '') as s, creation
		   from `tabAttendance Request` where docstatus < 2 and from_date <= %(d1)s and to_date >= %(d0)s""", arg, as_dict=True):
		if ar.docstatus == 1:
			k, st = "ok", "Approved"
		elif ar.s == "Rejected":
			k, st = "rej", "Rejected"
		else:
			k, st = "pend", OD_STAGE.get(ar.s, "Pending approval")
		label = ar.reason or "On duty"
		a, b = getdate(ar.from_date), getdate(ar.to_date)
		for d in _days_between(max(a, f), min(b, t)):
			cell(ar.employee, d).setdefault("od", []).append({"t": label, "st": st, "k": k, "age": age(ar.creation) if k == "pend" else 0})
		if k == "pend":
			add_pending(ar.employee, "On duty", label, a, b, st, ar.creation, ar.name)

	for r in frappe.db.sql("select name, employee, attendance_date, issue_type, status, creation from `tabJEW Attendance Regularization` where attendance_date between %(d0)s and %(d1)s", arg, as_dict=True):
		c = cell(r.employee, r.attendance_date)
		rejected = r.status == "Rejected"
		if r.issue_type == "Late Arrival":
			if not rejected:
				c["ls"] = 1                          # the system counted this late day
				if r.status == "Marked Half Day":
					c["lah"] = 1
			continue
		if r.issue_type in ("Late Coming", "Late Coming Check-in") and not rejected:
			c["lc"] = 1
		if r.issue_type == "Early Going" and not rejected:
			c["es"] = 1
		c.setdefault("rg", []).append({"i": r.issue_type, "st": r.status, "k": "pend" if r.status == "Pending" else "rej" if rejected else "ok"})
		if r.status == "Pending":
			add_pending(r.employee, "Regularization", r.issue_type, r.attendance_date, r.attendance_date, "Waiting for HR", r.creation, r.name)

	emps = frappe.db.sql(
		"""select name, employee_name, department, designation, company, holiday_list, default_shift, date_of_joining, ifnull(user_id, '') as user_id
		   from `tabEmployee` where status = 'Active'""", as_dict=True)
	sc = _scope()
	if sc is not None:
		emps = [e for e in emps if e.name in sc]
	hol = defaultdict(set)
	for h in frappe.db.sql("select parent, holiday_date from `tabHoliday` where parenttype = 'Holiday List' and holiday_date between %s and %s", (str(f), str(t))):
		hol[h[0]].add(str(getdate(h[1])))
	company_hl = dict(frappe.db.sql("select name, default_holiday_list from `tabCompany`"))
	pols = {}

	def policy_for(e):
		key = e.default_shift or ""
		if key not in pols:
			try:
				pols[key] = api._get_active_policy(employee=e.name, shift=e.default_shift or None)
			except Exception:
				pols[key] = None
		return pols[key]

	emp_out, cells_out, popset = [], {}, set()
	for e in emps:
		if not (e.user_id or e.name in cells or e.name in punches):
			continue
		popset.add(e.name)
		pol = policy_for(e)
		start = end = None
		grace_out = 0
		if pol:
			start = api._parse_time(pol.shift_start_time, dtime(9, 30))
			end = api._parse_time(pol.shift_end_time, dtime(18, 30))
			grace_out = int(pol.early_going_grace_minutes or 0)
		holset = hol.get(e.holiday_list or company_hl.get(e.company), set())
		joined = getdate(e.date_of_joining) if e.date_of_joining else None
		ecells = cells.get(e.name, {})
		mine = punches.get(e.name, {})
		for d in days:
			ds = str(d)
			if joined and d < joined:
				continue
			c = ecells.get(ds) or {}
			day_p = mine.get(ds, [])
			ins = [p for p in day_p if p.log_type == "IN"]
			outs = [p for p in day_p if p.log_type == "OUT"]
			if ins:
				c["in"] = _hhmm(min(p.time for p in ins))
			if outs:
				c["out"] = _hhmm(max(p.time for p in outs))
			real_in = [p.time for p in ins if p.dev not in MANUAL_DEVICES]
			real_out = [p.time for p in outs if p.dev not in MANUAL_DEVICES]
			if start and real_in:
				mins = (min(real_in) - datetime.combine(d, start)).total_seconds() / 60.0
				if mins > api.LATE_ARRIVAL_GRACE_MINUTES:
					c["late"] = int(mins)
			if end and real_out:
				mins = (datetime.combine(d, end) - max(real_out)).total_seconds() / 60.0
				if mins > grace_out:
					c["early"] = int(mins)
			lv, od = c.get("lv", []), c.get("od", [])
			astat = att.get((e.name, ds))
			inc = bool(ins) and not outs and d < today_d
			if inc:
				c["i"] = 1
				if not astat and not any(x["k"] == "ok" for x in lv + od):
					c["na"] = 1
			code = ""
			if any(x["k"] == "ok" and not x["h"] for x in lv):
				code = "L"
			elif any(x["k"] == "ok" for x in od):
				code = "OD"
			elif astat in ("Present", "Work From Home"):
				code = "P"
			elif astat == "Half Day":
				code = "HD"
			elif astat == "On Leave" or any(x["k"] == "ok" for x in lv):
				code = "L"
			elif any(x["k"] == "pend" for x in lv):
				code = "L?"
			elif any(x["k"] == "pend" for x in od):
				code = "OD?"
			elif astat == "Absent":
				code = "A"
			elif day_p:
				code = "I" if inc else "P"
			elif ds in holset:
				code = "H"
			if code:
				c["s"] = code
			if c:
				ecells[ds] = c
		cnt = {"late_sys": 0, "late_punch": 0, "early_sys": 0, "early_punch": 0, "reg": 0, "reg_p": 0, "od_days": 0, "leave_days": 0, "leave_p": 0, "inc": 0, "half": 0,
		       "pend": len(pend_names.get(e.name, ()))}
		for ds, c in ecells.items():
			cnt["late_sys"] += 1 if c.get("ls") else 0
			cnt["late_punch"] += 1 if c.get("late") else 0
			cnt["early_sys"] += 1 if c.get("es") else 0
			cnt["early_punch"] += 1 if c.get("early") else 0
			cnt["inc"] += 1 if c.get("i") else 0
			cnt["half"] += 1 if c.get("s") == "HD" else 0
			for x in c.get("rg", []):
				if x["i"] in EX_REG_ISSUES and x["k"] != "rej":
					cnt["reg"] += 1
				if x["k"] == "pend":
					cnt["reg_p"] += 1
			if ds not in holset:
				for x in c.get("lv", []):
					amt = 0.5 if x["h"] else 1
					if x["k"] == "ok":
						cnt["leave_days"] += amt
					elif x["k"] == "pend":
						cnt["leave_p"] += amt
				cnt["od_days"] += sum(1 for x in c.get("od", []) if x["k"] == "ok")
		emp_out.append({"id": e.name, "name": str(e.employee_name or e.name).strip(), "dept": e.department or "", "desig": e.designation or "",
		                "login": 1 if e.user_id else 0, "c": cnt})
		cells_out[e.name] = {ds: c for ds, c in ecells.items() if c}
	return {"days": [str(d) for d in days], "today": str(today_d), "employees": emp_out, "cells": cells_out,
	        "pending": sorted([p for p in pending if p["emp"] in popset], key=lambda p: -p["age"])}


@frappe.whitelist()
def get_exceptions(range=None, from_date=None, to_date=None):
	"""Late / early / regularization / on duty / leave for every app user, employee-wise and day by day (read-only)."""
	_require_access()
	f, t = _resolve_range(range, from_date, to_date)
	res = _exceptions(f, t)
	res.update({"range": {"from": str(f), "to": str(t)}, "generated_at": str(now_datetime())})
	return res


def _ex_match(c, chip):
	return (chip in (None, "", "all")
	        or (chip == "late" and (c["late_sys"] or c["late_punch"]))
	        or (chip == "early" and (c["early_sys"] or c["early_punch"]))
	        or (chip == "reg" and (c["reg"] or c["reg_p"]))
	        or (chip == "od" and c["od_days"])
	        or (chip == "leave" and (c["leave_days"] or c["leave_p"]))
	        or (chip == "inc" and c["inc"])
	        or (chip == "pend" and c["pend"]))


@frappe.whitelist()
def export_exceptions(range=None, from_date=None, to_date=None, filters=None):
	_require_access()
	f, t = _resolve_range(range, from_date, to_date)
	try:
		fl = json.loads(filters) if filters else {}
	except Exception:
		fl = {}
	res = _exceptions(f, t)
	q = str(fl.get("q") or "").strip().lower()
	at, pj = _emp_filter_sets(fl)
	rows = [e for e in res["employees"]
	        if (not q or q in e["name"].lower() or q in e["id"].lower()) and (not fl.get("dept") or e["dept"] == fl["dept"])
	        and (at is None or e["id"] in at) and (pj is None or e["id"] in pj) and _ex_match(e["c"], fl.get("chip"))]
	rows.sort(key=lambda e: e["name"].lower())
	grid = len(res["days"]) <= 31
	head = ["Employee ID", "Employee", "Department", "Designation", "App login", "Late (system)", "Late (punch time)", "Early (system)", "Early (punch time)",
	        "Regularization", "Pending regularization", "On duty days", "Leave days", "Pending leave days", "Incomplete days", "Half days", "Pending approvals"]
	if grid:
		head += [d[5:] for d in res["days"]]
	data = [head]
	for e in rows:
		c = e["c"]
		line = [e["id"], e["name"], e["dept"], e["desig"], "Yes" if e["login"] else "No", c["late_sys"], c["late_punch"], c["early_sys"], c["early_punch"],
		        c["reg"], c["reg_p"], c["od_days"], c["leave_days"], c["leave_p"], c["inc"], c["half"], c["pend"]]
		if grid:
			mine = res["cells"].get(e["id"], {})
			for d in res["days"]:
				x = mine.get(d) or {}
				line.append((x.get("s") or "") + (" late" if x.get("late") else ""))
		data.append(line)
	widths = [14, 26, 20, 22, 10, 11, 12, 11, 12, 13, 14, 12, 10, 14, 13, 9, 14] + ([9] * (len(head) - 17))
	data, widths, _fz = _add_post_project(data, widths)
	xlsx = make_xlsx(data, "Exceptions", column_widths=widths, header_index=0)
	provide_binary_file("Exceptions %s to %s" % (f, t), "xlsx", xlsx.getvalue())


# ----------------------------------------------------------------------------- attendance report (month-wise / year-wise) + leave / half day / on duty
# Mark IN / Mark OUT, day status, leave, half day and on duty for everyone the viewer may see (a Department Head: own team
# only, see _scope), for a whole month (day by day) or a whole year (month by month), with an Excel export. Read-only.
RP_CODES = {"P": "Present", "HD": "Half day", "A": "Absent", "L": "Leave", "OD": "On duty", "H": "Holiday", "WO": "Week off"}


def _report_period(period=None, month=None, year=None):
	"""('month' | 'year', first day, last day, label)."""
	import calendar
	from datetime import date

	t = getdate(today())
	if str(period or "") == "year":
		y = cint(year) or t.year
		if y < 2000 or y > t.year + 1:
			y = t.year
		return "year", date(y, 1, 1), date(y, 12, 31), str(y)
	m = re.match(r"^\s*(\d{4})-(\d{1,2})\s*$", str(month or ""))
	y, mo = (int(m.group(1)), int(m.group(2))) if m else (t.year, t.month)
	if not (1 <= mo <= 12) or y < 2000:
		y, mo = t.year, t.month
	return "month", date(y, mo, 1), date(y, mo, calendar.monthrange(y, mo)[1]), "%s %d" % (calendar.month_name[mo], y)


def _blank_tot():
	return {"p": 0, "hd": 0, "l": 0.0, "od": 0, "a": 0, "nr": 0, "off": 0, "late": 0, "early": 0, "inc": 0, "wd": 0, "md": 0, "mins": 0}


def _add_tot(t, c):
	s = c.get("s")
	if s == "P":
		t["p"] += 1
	elif s == "HD":
		t["hd"] += 1
		if c.get("hr") == "Half-day leave":
			t["l"] += 0.5
	elif s == "L":
		t["l"] += 1
	elif s == "OD":
		t["od"] += 1
	elif s == "A":
		t["a"] += 1
		t["nr"] += 1 if c.get("nr") else 0
	elif s in ("H", "WO"):
		t["off"] += 1
	t["late"] += 1 if c.get("late") else 0
	t["early"] += 1 if c.get("early") else 0
	t["inc"] += 1 if c.get("i") else 0
	t["wd"] += 1 if c.get("in") else 0
	t["md"] += 1 if c.get("m") else 0
	t["mins"] += cint(c.get("m"))


def _leave_state(la):
	if la.docstatus == 1 and la.status == "Approved":
		return "ok", "Approved"
	if la.docstatus == 1 and la.status == "Rejected":
		return "rej", str(la.stage or "Rejected").replace("Department Head", "Dept Head")
	if la.docstatus == 0 and la.status == "Open":
		return "pend", LEAVE_STAGE.get(la.stage, "Pending")
	return None, None


def _shift_minutes(ids, f, t):
	"""Shift duty (Rules Center "mark.shift_work"): hours of the day = every Mark In -> Mark Out that STARTED on the day, added up; a
	night shift's Mark Out next morning closes the night's Mark In (same rule as api._shift_day_summary, one query for everyone).
	-> (shift-duty employees, {(employee, day): (minutes, "HH:MM" of a Mark Out that fell on the next morning)})"""
	from datetime import timedelta

	api = _api()
	win = {e: timedelta(hours=api._night_out_hours(e)) for e in ids if api._shift_pairs(e)}
	if not win:
		return set(), {}
	days, cur, emp = defaultdict(list), None, None
	for r in frappe.db.sql("""select employee, log_type, time from `tabEmployee Checkin`
	                          where employee in %(e)s and time >= %(f)s and time < %(t)s order by employee, time""",
	                       {"e": tuple(win), "f": "%s 00:00:00" % f, "t": "%s 00:00:00" % add_days(t, 2)}, as_dict=True):
		if r.employee != emp:
			emp, cur = r.employee, None
		tm = get_datetime(r.time).replace(second=0, microsecond=0)
		if r.log_type == "IN":
			cur = [tm, None]
			if tm.date() <= t:
				days[(emp, str(tm.date()))].append(cur)
		elif cur and (tm.date() == cur[0].date() or (cur[1] is None and tm - cur[0] <= win[emp])):
			cur[1] = tm
	out = {}
	for key, ses in days.items():
		done = [s for s in ses if s[1]]
		if done:
			last = done[-1][1]
			out[key] = (sum(int((b - a).total_seconds() // 60) for a, b in done), _hhmm(last) if str(last.date()) != key[1] else "")
	return set(win), out


def _report(period, f, t, label):
	"""Everything both report tabs need for [f, t]: employees with totals, day cells (month) or month totals (year), and
	the leave / half day / on duty entries."""
	from datetime import datetime, time as dtime

	api = _api()
	sc = _scope()
	today_d = getdate(today())
	days = _days_between(f, t)
	is_month = period == "month"
	res = {"period": period, "label": label, "from": str(f), "to": str(t), "today": str(today_d),
	       "months": sorted({str(d)[:7] for d in days}), "days": [str(d) for d in days] if is_month else [],
	       "employees": [], "cells": {}, "mo": {}, "records": [], "viewer": _viewer(), "generated_at": str(now_datetime())}
	if sc is not None and not sc:
		return res
	arg = {"f": "%s 00:00:00" % f, "t1": "%s 00:00:00" % add_days(t, 1), "d0": str(f), "d1": str(t)}
	ef = ""
	if sc is not None:
		arg["sc"] = tuple(sc)
		ef = " and employee in %(sc)s"

	# first IN / last OUT per employee per day (+ the first / last REAL punch, not HR-entered, for late / early)
	pun = {}
	for p in frappe.db.sql(
		"""select employee, date(time) as d,
		          min(case when log_type = 'IN' then time end) as fin, max(case when log_type = 'OUT' then time end) as lout,
		          min(case when log_type = 'IN' and ifnull(device_id, '') not in ('', 'Manual (HR)') then time end) as rin,
		          max(case when log_type = 'OUT' and ifnull(device_id, '') not in ('', 'Manual (HR)') then time end) as rout
		   from `tabEmployee Checkin` where time >= %(f)s and time < %(t1)s""" + ef + " group by employee, date(time)", arg, as_dict=True):
		pun[(p.employee, str(p.d))] = p

	att = {}
	for a in frappe.db.sql("""select employee, attendance_date, status, ifnull(leave_type, '') as leave_type from `tabAttendance`
	                          where docstatus = 1 and attendance_date between %(d0)s and %(d1)s""" + ef, arg, as_dict=True):
		att[(a.employee, str(a.attendance_date))] = a

	lv_day, od_day, records = defaultdict(list), defaultdict(list), []
	for la in frappe.db.sql(
		"""select name, employee, leave_type, from_date, to_date, half_day, half_day_date, ifnull(custom_half_day_type, '') as htype,
		          total_leave_days, docstatus, status, ifnull(jew_hrms_approval_status, '') as stage, ifnull(jew_cancel_status, '') as cancel,
		          description, posting_date, creation
		   from `tabLeave Application` where docstatus < 2 and from_date <= %(d1)s and to_date >= %(d0)s""" + ef, arg, as_dict=True):
		k, st = _leave_state(la)
		if not k:
			continue
		a, b = getdate(la.from_date), getdate(la.to_date)
		hd = (getdate(la.half_day_date) if la.half_day_date else (a if a == b else None)) if cint(la.half_day) else None
		for d in _days_between(max(a, f), min(b, t)):
			lv_day[(la.employee, str(d))].append({"t": la.leave_type, "h": 1 if hd == d else 0, "k": k})
		records.append({"id": la.name, "emp": la.employee, "kind": "Leave", "type": la.leave_type or "Leave", "from": str(a), "to": str(b),
		                "days": flt(la.total_leave_days), "half": 1 if hd else 0, "hdate": str(hd) if hd else "", "htype": la.htype,
		                "k": k, "st": st, "cx": 1 if k == "ok" and la.cancel.startswith("Pending") else 0,
		                "why": re.sub(r"<[^>]+>", " ", str(la.description or "")).strip()[:300], "on": str(getdate(la.posting_date or la.creation))})

	for ar in frappe.db.sql(
		"""select name, employee, from_date, to_date, reason, explanation, half_day, half_day_date, ifnull(custom_half_day_type, '') as htype,
		          docstatus, ifnull(jew_od_status, '') as s, creation
		   from `tabAttendance Request` where docstatus < 2 and from_date <= %(d1)s and to_date >= %(d0)s""" + ef, arg, as_dict=True):
		if ar.docstatus == 1:
			k, st = "ok", "Approved"
		elif ar.s == "Rejected":
			k, st = "rej", "Rejected"
		else:
			k, st = "pend", OD_STAGE.get(ar.s, "Pending approval")
		a, b = getdate(ar.from_date), getdate(ar.to_date)
		hd = (getdate(ar.half_day_date) if ar.half_day_date else (a if a == b else None)) if cint(ar.half_day) else None
		what = ar.reason or "On Duty"
		for d in _days_between(max(a, f), min(b, t)):
			od_day[(ar.employee, str(d))].append({"t": what, "h": 1 if hd == d else 0, "k": k})
		records.append({"id": ar.name, "emp": ar.employee, "kind": "On duty", "type": what, "from": str(a), "to": str(b),
		                "days": ((b - a).days + 1) - (0.5 if hd else 0), "half": 1 if hd else 0, "hdate": str(hd) if hd else "", "htype": ar.htype,
		                "k": k, "st": st, "cx": 0, "why": str(ar.explanation or "").strip()[:300], "on": str(getdate(ar.creation))})

	reg_hd = {(r[0], str(r[1])) for r in frappe.db.sql(
		"""select employee, attendance_date from `tabJEW Attendance Regularization`
		   where status = 'Marked Half Day' and attendance_date between %(d0)s and %(d1)s""" + ef, arg)}

	hol = defaultdict(dict)
	for h in frappe.db.sql("select parent, holiday_date, weekly_off from `tabHoliday` where parenttype = 'Holiday List' and holiday_date between %s and %s", (str(f), str(t))):
		hol[h[0]][str(getdate(h[1]))] = "WO" if cint(h[2]) else "H"
	company_hl = dict(frappe.db.sql("select name, default_holiday_list from `tabCompany`"))

	# Attendance is only tracked from an employee's first punch / attendance record: before that a day with nothing on it is
	# "not tracked yet", not "absent" (capture started mid-2026, and some people joined the app later).
	since = {}
	for r in frappe.db.sql(
		"""select employee, min(d) from (
		       select employee, min(date(time)) as d from `tabEmployee Checkin` where 1 = 1""" + ef + """ group by employee
		       union all
		       select employee, min(attendance_date) as d from `tabAttendance` where docstatus = 1""" + ef + """ group by employee
		   ) x group by employee""", arg):
		if r[1]:
			since[r[0]] = getdate(r[1])

	has_data = {k[0] for k in pun} | {k[0] for k in att} | {r["emp"] for r in records}
	arg["hd"] = tuple(has_data) or ("",)
	emps = frappe.db.sql(
		"""select name, employee_name, department, designation, company, holiday_list, default_shift, date_of_joining, relieving_date, status,
		          ifnull(user_id, '') as user_id
		   from `tabEmployee`
		   where status = 'Active'"""   # 16 Dec 2026: Active only (was: also employees who left in the period / had data)
		+ (" and name in %(sc)s" if sc is not None else "") + " order by employee_name", arg, as_dict=True)
	shift_emps, shift_min = _shift_minutes([e.name for e in emps if e.name in has_data], f, t)

	pols = {}

	def policy_for(e):
		key = e.default_shift or ""
		if key not in pols:
			try:
				pols[key] = api._get_active_policy(employee=e.name, shift=e.default_shift or None)
			except Exception:
				pols[key] = None
		return pols[key]

	keep = set()
	for e in emps:
		# HR / Admin view: skip people who neither use the app nor have any record in the period (drivers, labour rolls...).
		# A Department Head always sees their whole team.
		if sc is None and not (e.user_id or e.name in has_data):
			continue
		keep.add(e.name)
		pol = policy_for(e)
		start = end = None
		grace_out = 0
		if pol:
			start = api._parse_time(pol.shift_start_time, dtime(9, 30))
			end = api._parse_time(pol.shift_end_time, dtime(18, 30))
			grace_out = int(pol.early_going_grace_minutes or 0)
		holmap = hol.get(e.holiday_list or company_hl.get(e.company), {})
		joined = getdate(e.date_of_joining) if e.date_of_joining else None
		left = getdate(e.relieving_date) if e.relieving_date else None
		tracked = since.get(e.name)
		tot, per_m, ecells = _blank_tot(), {}, {}
		for d in days:
			if (joined and d < joined) or (left and d > left):
				continue
			ds = str(d)
			key = (e.name, ds)
			c = {}
			p = pun.get(key)
			off = holmap.get(ds)
			if p:
				if p.fin:
					c["in"] = _hhmm(p.fin)
				if p.lout:
					c["out"] = _hhmm(p.lout)
				if p.fin and p.lout and get_datetime(p.lout) > get_datetime(p.fin):
					c["m"] = int((get_datetime(p.lout) - get_datetime(p.fin)).total_seconds() // 60)
				if e.name in shift_emps:   # shift duty: all the day's shifts added up, a night shift counts for the day it started
					c.pop("m", None)
					sm = shift_min.get(key)
					if sm:
						c["m"] = sm[0]
						if sm[1]:
							c["nx"] = sm[1]
				# no late / early on a holiday or week off the employee chose to work
				if start and p.rin and not off:
					mins = (get_datetime(p.rin) - datetime.combine(d, start)).total_seconds() / 60.0
					if mins > api.LATE_ARRIVAL_GRACE_MINUTES:
						c["late"] = int(mins)
				if end and p.rout and not off:
					mins = (datetime.combine(d, end) - get_datetime(p.rout)).total_seconds() / 60.0
					if mins > grace_out:
						c["early"] = int(mins)
				if p.fin and not p.lout and d < today_d and not c.get("nx"):
					c["i"] = 1
			a = att.get(key)
			astat = a.status if a else None
			lv_all = lv_day.get(key, [])
			lv = [x for x in lv_all if x["k"] == "ok"]
			od = [x for x in od_day.get(key, []) if x["k"] == "ok"]
			if not astat and off and not p and not od:
				code = off
			elif astat == "On Leave" or any(not x["h"] for x in lv):
				code = "L"
			elif astat == "Half Day" or any(x["h"] for x in lv):
				code = "HD"
			elif od:
				code = "OD"
			elif astat in ("Present", "Work From Home"):
				code = "P"
			elif astat == "Absent":
				code = "A"
			elif p:
				code = "P"
			elif off:
				code = off
			elif d < today_d and tracked and d >= tracked:
				code = "A"
				c["nr"] = 1          # no punch, no attendance, no leave, no on duty
			else:
				code = ""
			if code:
				c["s"] = code
			lt = (a.leave_type if a and a.leave_type else "") or (lv[0]["t"] if lv else "")
			if code in ("L", "HD") and lt:
				c["lt"] = lt
			if code == "HD":
				c["hr"] = "Half-day leave" if (any(x["h"] for x in lv) or (a and a.leave_type)) else ("Late arrival" if key in reg_hd else "Half day")
			if od:
				c["od"] = od[0]["t"] + (" (half day)" if od[0]["h"] else "")
			lp = [x for x in lv_all if x["k"] == "pend"]
			if lp:
				c["lp"] = lp[0]["t"]
			if any(x["k"] == "pend" for x in od_day.get(key, [])):
				c["odp"] = 1
			if not c:
				continue
			if is_month:
				ecells[ds] = c
			if d <= today_d:
				_add_tot(tot, c)
				_add_tot(per_m.setdefault(ds[:7], _blank_tot()), c)
		res["employees"].append({"id": e.name, "name": str(e.employee_name or e.name).strip(), "dept": e.department or "", "desig": e.designation or "",
		                         "login": 1 if e.user_id else 0, "left": str(left) if e.status != "Active" and left else "",
		                         "since": str(tracked) if tracked else "", "c": tot})
		if is_month:
			res["cells"][e.name] = ecells
		else:
			res["mo"][e.name] = per_m

	# Half days that are not a half-day leave (late arrival / short hours marked by the system or HR)
	for (emp, ds), a in att.items():
		if a.status != "Half Day" or emp not in keep or a.leave_type or any(x["h"] and x["k"] == "ok" for x in lv_day.get((emp, ds), [])):
			continue
		p = pun.get((emp, ds))
		bits = ["IN " + _hhmm(p.fin) if p and p.fin else "", "OUT " + _hhmm(p.lout) if p and p.lout else ""]
		records.append({"id": "HD:%s:%s" % (emp, ds), "emp": emp, "kind": "Half day", "type": "Late arrival" if (emp, ds) in reg_hd else "Half day (attendance)",
		                "from": ds, "to": ds, "days": 0.5, "half": 1, "hdate": ds, "htype": "", "k": "ok", "st": "Marked", "cx": 0,
		                "why": " · ".join(x for x in bits if x), "on": ds})

	# Late coming / Early going requests (JEW Late Early Application) - shown on the Leave & on duty tab, not counted as leave days
	for le in frappe.db.sql(
		"""select name, employee, application_type, application_date, expected_time, reason, status, ifnull(jew_cancel_status, '') as cancel, creation
		   from `tabJEW Late Early Application` where status <> 'Cancelled' and application_date between %(d0)s and %(d1)s""" + ef, arg, as_dict=True):
		k = "ok" if le.status == "Approved" else "rej" if le.status == "Rejected" else "pend"
		early = le.application_type == "Early Going"
		x = _tstr(le.expected_time) if le.expected_time else ""
		ds = str(getdate(le.application_date))
		records.append({"id": le.name, "emp": le.employee, "kind": "Early going" if early else "Late coming",
		                "type": (("Leave at " if early else "Arrive at ") + x) if x else le.application_type, "from": ds, "to": ds,
		                "days": 0, "half": 0, "hdate": "", "htype": "", "k": k,
		                "st": "Approved" if k == "ok" else "Rejected" if k == "rej" else LE_STAGE.get(le.status, "Pending"),
		                "cx": 1 if k == "ok" and le.cancel.startswith("Pending") else 0,
		                "why": str(le.reason or "").strip()[:300], "on": str(getdate(le.creation))})
	res["records"] = sorted((r for r in records if r["emp"] in keep), key=lambda r: (r["from"], r["id"]), reverse=True)
	# face / location / mobile for the report's "Face not registered" / "Location not assigned" chips, the WhatsApp button
	# and the employee popup
	info = _setup_info([e["id"] for e in res["employees"]])
	for e in res["employees"]:
		e.update(info.get(e["id"]) or {})
	return res


@frappe.whitelist()
def get_attendance_report(period=None, month=None, year=None):
	"""Month-wise (day by day) or year-wise (month by month) attendance: Mark IN / OUT, status, leave, half day, on duty."""
	_require_access()
	per, f, t, label = _report_period(period, month, year)
	return _report(per, f, t, label)


def _add_post_project(rows, widths=None, freeze=None):
	"""Every sheet that lists employees (an "Employee ID" column in row 1) also gets the employee's Designation (post) and
	Project, right after Employee / Department (Project right after an existing Designation). Done here once so every Excel
	export carries them. Returns (rows, widths, freeze) with the widths / freeze pane moved to match. Never raises."""
	try:
		if not rows or "Employee ID" not in list(rows[0]):
			return rows, widths, freeze
		head = list(rows[0])
		add = [c for c in ("Designation", "Project") if c not in head]
		if not add:
			return rows, widths, freeze
		idc = head.index("Employee ID")
		if "Designation" in head:
			pos = head.index("Designation") + 1
		else:
			pos = max(head.index(c) for c in ("Employee ID", "Employee", "Department") if c in head) + 1
		ids = sorted({r[idc] for r in rows[1:] if len(r) > idc and r[idc]})
		emp = {e.name: e for e in frappe.get_all("Employee", filters={"name": ["in", ids or ["__none__"]]}, fields=["name", "designation", "custom_project"])} \
			if frappe.db.has_column("Employee", "custom_project") else {}
		projects = {p.name: p.project_name for p in frappe.get_all("Project", fields=["name", "project_name"])}
		out = [head[:pos] + add + head[pos:]]
		for r in rows[1:]:
			r = list(r)
			if not any(v not in (None, "") for v in r):
				out.append(r)
				continue
			e = emp.get(r[idc]) if len(r) > idc else None
			vals = []
			if "Designation" in add:
				vals.append((e.designation or "") if e else "")
			if "Project" in add:
				vals.append(projects.get(e.custom_project, e.custom_project or "") if e else "")
			r = r + [""] * (pos - len(r)) if len(r) < pos else r
			out.append(r[:pos] + vals + r[pos:])
		if widths:
			widths = list(widths)
			if len(widths) >= pos:
				widths = widths[:pos] + [22 if c == "Designation" else 16 for c in add] + widths[pos:]
		if freeze:
			from openpyxl.utils.cell import column_index_from_string, coordinate_from_string, get_column_letter as _gcl
			col, row = coordinate_from_string(freeze)
			ci = column_index_from_string(col)
			if ci - 1 > pos - 1:
				freeze = "%s%s" % (_gcl(ci + len(add)), row)
		return out, widths, freeze
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Punch audit: designation / project columns failed")
		return rows, widths, freeze


def _xlsx_book(sheets):
	"""[(title, rows, widths, freeze)] -> .xlsx bytes. Row 1 of each sheet is a bold, frozen, filterable header."""
	from datetime import date

	import openpyxl
	from openpyxl.styles import Alignment, Font, PatternFill
	from openpyxl.utils import get_column_letter
	from frappe.utils.xlsxutils import ILLEGAL_CHARACTERS_RE

	wb = openpyxl.Workbook()
	wb.remove(wb.active)
	head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="4F46E5")
	sheets = [(t,) + _add_post_project(r, w, fz) for t, r, w, fz in sheets]
	for title, rows, widths, freeze in sheets:
		ws = wb.create_sheet(re.sub(r"[\\/*?:\[\]]", " ", title)[:31])
		for r in rows:
			ws.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v for v in r])
			for i, v in enumerate(r):
				if isinstance(v, date):
					ws.cell(row=ws.max_row, column=i + 1).number_format = "DD-MM-YYYY"
		for cell in ws[1]:
			cell.font, cell.fill = head_font, head_fill
			cell.alignment = Alignment(vertical="center", wrap_text=True)
		for i, w in enumerate(widths or []):
			ws.column_dimensions[get_column_letter(i + 1)].width = w
		ws.freeze_panes = freeze or "A2"
		if ws.max_row > 1:
			ws.auto_filter.ref = ws.dimensions
	out = io.BytesIO()
	wb.save(out)
	return out.getvalue()


def _hrs(mins):
	return round(cint(mins) / 60.0, 2) if mins else ""


def _pdays(c):
	return c["p"] + c["od"] + c["hd"] * 0.5


def _cell_note(c):
	bits = []
	if c.get("lt"):
		bits.append(c["lt"])
	if c.get("s") == "HD" and c.get("hr"):
		bits.append(c["hr"])
	if c.get("od"):
		bits.append(c["od"])
	if c.get("nr"):
		bits.append("No punch / no leave / no on duty")
	if c.get("i"):
		bits.append("IN without OUT")
	if c.get("nx"):
		bits.append("Mark OUT %s next morning" % c["nx"])
	if c.get("lp"):
		bits.append("Leave applied (%s) - pending" % c["lp"])
	if c.get("odp"):
		bits.append("On duty requested - pending")
	return " · ".join(bits)


RP_SUM_HEAD = ["Employee ID", "Employee", "Department", "Designation", "Tracked from", "Present", "Half day", "On duty", "Leave days", "Absent",
               "of which no record", "Holiday / week off", "Present days (P + OD + ½ HD)", "Late days", "Early going days", "IN without OUT",
               "Total hours", "Avg hours / day", "Face", "Assigned location"]
RP_SUM_W = [14, 28, 20, 22, 12, 9, 9, 9, 10, 9, 11, 11, 14, 9, 11, 11, 11, 11, 16, 26]
FACE_TXT = {"ok": "Approved", "pending": "Pending approval", "none": "Not registered"}
LV_HEAD = ["Type", "Employee ID", "Employee", "Department", "Leave / duty / late-early detail", "From", "To", "Days", "Half day", "Half",
           "Status", "Reason / details", "Applied on", "Reference"]
LV_W = [11, 14, 28, 20, 20, 12, 12, 7, 10, 12, 26, 44, 12, 22]
LE_KINDS = ("Late coming", "Early going")


def _sum_row(e, c):
	return [e["id"], e["name"], e["dept"], e["desig"], getdate(e["since"]) if e.get("since") else "No record yet",
	        c["p"], c["hd"], c["od"], c["l"], c["a"], c["nr"], c["off"], _pdays(c),
	        c["late"], c["early"], c["inc"], _hrs(c["mins"]), round(c["mins"] / 60.0 / c["md"], 2) if c["md"] else "",
	        FACE_TXT.get(e.get("face"), ""),
	        ", ".join(e.get("locs") or []) or ("Not required" if e.get("lopt") else "Not assigned")]


def _lv_rows(recs, byid):
	rows = [LV_HEAD]
	for r in recs:
		e = byid.get(r["emp"]) or {"name": r["emp"], "dept": ""}
		rows.append([r["kind"], r["emp"], e["name"], e["dept"], r["type"], getdate(r["from"]), getdate(r["to"]), "" if r["kind"] in LE_KINDS else r["days"],
		             (getdate(r["hdate"]) if r["hdate"] else "Yes") if r["half"] else "", r["htype"],
		             r["st"] + (" (cancellation requested)" if r["cx"] else ""), r["why"], getdate(r["on"]) if r["on"] else "",
		             "" if r["id"].startswith("HD:") else r["id"]])
	return rows


def _rec_match(r, chip, st, day=""):
	if day and not (r["from"] <= day <= r["to"]):
		return False
	if chip == "leave" and r["kind"] != "Leave":
		return False
	if chip == "od" and r["kind"] != "On duty":
		return False
	if chip == "late" and r["kind"] != "Late coming":
		return False
	if chip == "early" and r["kind"] != "Early going":
		return False
	# with one day picked, a half day counts only when it falls on that day
	if chip == "half" and not (r["half"] and (not day or not r["hdate"] or r["hdate"] == day)):
		return False
	if st in ("ok", "pend", "rej") and r["k"] != st:
		return False
	return True


@frappe.whitelist()
def export_attendance_report(period=None, month=None, year=None, view=None, filters=None):
	"""Excel workbook. view="att": summary + Mark IN / OUT (+ register grid) for a month, or year summary + month-wise for a
	year, plus the leave / on duty sheet. view="lv": the leave, half day and on duty list (with the page's chip / status filter)."""
	_require_access()
	per, f, t, label = _report_period(period, month, year)
	res = _report(per, f, t, label)
	try:
		fl = json.loads(filters) if filters else {}
	except Exception:
		fl = {}
	q, dept, only = str(fl.get("q") or "").strip().lower(), fl.get("dept") or "", fl.get("emp") or ""
	setup = (fl.get("setup") or "") if view != "lv" and not only else ""
	at, pj = _emp_filter_sets(fl)
	emps = sorted((e for e in res["employees"]
	               if (not q or q in e["name"].lower() or q in e["id"].lower()) and (not dept or e["dept"] == dept) and (not only or e["id"] == only)
	               and (at is None or e["id"] in at) and (pj is None or e["id"] in pj) and _setup_match(e, setup)),
	              key=lambda e: e["name"].lower())
	byid = {e["id"]: e for e in emps}
	recs = [r for r in res["records"] if r["emp"] in byid]
	lv_sheet = ("Leave & On duty", _lv_rows(recs, byid), LV_W, "D2")

	if view == "lv":
		# Leave & on duty tab with "Today" / "Date" picked: only entries covering that day (the day is inside the loaded month)
		day = str(fl.get("day") or "").strip()
		if not (re.match(r"^\d{4}-\d{2}-\d{2}$", day) and str(f) <= day <= str(t)):
			day = ""
		if day:
			recs = [r for r in recs if r["from"] <= day <= r["to"]]
			label = getdate(day).strftime("%d-%m-%Y")
		shown = [r for r in recs if _rec_match(r, fl.get("chip"), fl.get("st"), day)]
		summ = [["Employee ID", "Employee", "Department", "Leave days (approved)", "Leave days (pending)", "Half days (approved)",
		         "On duty days (approved)", "Late coming (approved)", "Early going (approved)", "Pending requests", "Rejected"]]
		for e in emps:
			mine = [r for r in recs if r["emp"] == e["id"]]
			if not mine:
				continue
			summ.append([e["id"], e["name"], e["dept"],
			             sum(r["days"] for r in mine if r["kind"] == "Leave" and r["k"] == "ok"),
			             sum(r["days"] for r in mine if r["kind"] == "Leave" and r["k"] == "pend"),
			             sum(1 for r in mine if r["half"] and r["k"] == "ok"),
			             sum(r["days"] for r in mine if r["kind"] == "On duty" and r["k"] == "ok"),
			             sum(1 for r in mine if r["kind"] == "Late coming" and r["k"] == "ok"),
			             sum(1 for r in mine if r["kind"] == "Early going" and r["k"] == "ok"),
			             sum(1 for r in mine if r["k"] == "pend"), sum(1 for r in mine if r["k"] == "rej")])
		sheets = [("Leave & On duty", _lv_rows(shown, byid), LV_W, "D2"), ("Employee summary", summ, [14, 28, 20, 14, 14, 14, 14, 14, 14, 12, 10], "C2")]
		name = "Leave half day on duty %s" % label
	elif per == "month":
		summary = [RP_SUM_HEAD] + [_sum_row(e, e["c"]) for e in emps]
		inout = [["Date", "Day", "Employee ID", "Employee", "Department", "Status", "Mark IN", "Mark OUT", "Hours", "Late (min)", "Early going (min)", "Remarks"]]
		grid_head = ["Employee ID", "Employee", "Department"] + [getdate(d).strftime("%d %a") for d in res["days"]] + ["P", "HD", "OD", "Leave", "A", "Off", "Present days", "Total hours"]
		grid = [grid_head]
		for e in emps:
			cells = res["cells"].get(e["id"], {})
			line = [e["id"], e["name"], e["dept"]]
			for ds in res["days"]:
				c = cells.get(ds)
				if not c:
					line.append("")
					continue
				line.append(((c.get("s") or "") + (" %s-%s" % (c.get("in") or "--", c.get("out") or "--") if c.get("in") or c.get("out") else "")).strip())
				if ds > res["today"] and not c.get("s"):
					continue
				dd = getdate(ds)
				inout.append([dd, dd.strftime("%a"), e["id"], e["name"], e["dept"], RP_CODES.get(c.get("s"), ""), c.get("in") or "", c.get("out") or "",
				              _hrs(c.get("m")), c.get("late") or "", c.get("early") or "", _cell_note(c)])
			ct = e["c"]
			grid.append(line + [ct["p"], ct["hd"], ct["od"], ct["l"], ct["a"], ct["off"], _pdays(ct), _hrs(ct["mins"])])
		sheets = [("Summary", summary, RP_SUM_W, "C2"),
		          ("Mark In-Out", inout, [12, 6, 14, 28, 20, 10, 9, 9, 7, 9, 11, 46], "E2"),
		          ("Register", grid, [14, 28, 20] + [15] * len(res["days"]) + [6, 6, 6, 7, 6, 6, 10, 10], "D2"),
		          lv_sheet]
		name = "Attendance report %s" % label
	else:
		summary = [RP_SUM_HEAD] + [_sum_row(e, e["c"]) for e in emps]
		cur = res["today"][:7]
		months = [m for m in res["months"] if m <= cur]
		mw = [["Employee ID", "Employee", "Department", "Month", "Present", "Half day", "On duty", "Leave days", "Absent", "Holiday / week off",
		       "Present days", "Late days", "Early going days", "Total hours"]]
		pg = [["Employee ID", "Employee", "Department"] + [getdate(m + "-01").strftime("%b %Y") for m in months] + ["Total"]]
		for e in emps:
			mo = res["mo"].get(e["id"], {})
			line = [e["id"], e["name"], e["dept"]]
			for m in months:
				c = mo.get(m)
				if c and not (c["p"] or c["hd"] or c["od"] or c["l"] or c["a"]):
					c = None              # nothing but holidays / week offs (before the employee's first record)
				line.append(_pdays(c) if c else "")
				if c:
					mw.append([e["id"], e["name"], e["dept"], getdate(m + "-01").strftime("%b %Y"), c["p"], c["hd"], c["od"], c["l"], c["a"], c["off"],
					           _pdays(c), c["late"], c["early"], _hrs(c["mins"])])
			pg.append(line + [_pdays(e["c"])])
		sheets = [("Year summary", summary, RP_SUM_W, "C2"),
		          ("Month-wise", mw, [14, 28, 20, 10, 9, 9, 9, 10, 9, 11, 11, 9, 11, 11], "E2"),
		          ("Present days by month", pg, [14, 28, 20] + [10] * len(months) + [10], "D2"),
		          lv_sheet]
		name = "Attendance report %s" % label
	if only and byid:
		name += " - " + byid[only]["name"]
	provide_binary_file(name, "xlsx", _xlsx_book(sheets))


# ---- Live check: who must do the live face scan (turn head / blink) before Mark In / Mark Out --------------------
# Employee.custom_live_face_check, read by liveness_service.active_for(). Who may switch it (site_config):
#   jew_hrms_live_check_hr     list of user emails -> may switch anyone. When this list is set, HR roles alone do not
#                              give the switch; when it is not set, LIVE_HR_ROLES do.
#   jew_hrms_live_check_heads  list of user emails -> Dept Heads who may switch their own team only.
# Admin / System Manager roles alone never give the switch. Nobody switches their own.
LIVE_FLAG = "custom_live_face_check"
LIVE_HR_ROLES = {"HR Manager", "JEW HRMS HR", "JEW HRMS Owner"}


def _conf_emails(key):
	return {str(e).strip().lower() for e in (frappe.conf.get(key) or []) if e}


def _live_check_rights():
	"""None = may switch anyone; a set = may switch these employees (an allowed Dept Head's team); False = no switching."""
	user = frappe.session.user
	if user == "Administrator":
		return None
	emails = _user_emails(user)
	hr = _conf_emails("jew_hrms_live_check_hr")
	if (emails & hr) if hr else (set(frappe.get_roles(user)) & LIVE_HR_ROLES):
		return None
	if emails & _conf_emails("jew_hrms_live_check_heads"):
		return set(_team_ids(user))
	return False


def _face_counts(ids):
	"""employee -> (approved face, waiting for approval)"""
	out = {}
	if not ids or not frappe.db.table_exists("JEW Employee Face"):
		return out
	has_appr = frappe.db.has_column("JEW Employee Face", "approval_status")
	for r in frappe.db.sql("""select employee, sum(is_active = 1) ok, %s pend from `tabJEW Employee Face` where employee in %%(ids)s group by employee"""
	                       % ("sum(approval_status = 'Pending Approval')" if has_appr else "0"), {"ids": tuple(ids)}, as_dict=True):
		out[r.employee] = (cint(r.ok), cint(r.pend))
	return out


def _norm_mobile(v):
	"""An Indian mobile number as 10 digits ("" when it does not look like one). Accepts +91 / 91 / 0 prefixes, spaces, dashes."""
	d = re.sub(r"\D", "", re.sub(r"\.0+$", "", str(v or "").strip()))   # "9876543210.0" from an Excel import
	if len(d) == 12 and d.startswith("91"):
		d = d[2:]
	elif len(d) == 11 and d.startswith("0"):
		d = d[1:]
	return d if len(d) == 10 and d[0] in "6789" else ""


def _setup_info(ids):
	"""employee -> what Mark In needs and how to reach the person: face ("ok" approved / "pending" waiting for approval /
	"none"), active assigned locations, location not required, self face registration, dept head name, project, mobile
	(Employee.cell_number, else the user's mobile) and whether the employee is active."""
	out = {}
	if not ids:
		return out
	ids = tuple(ids)
	cols = set(frappe.db.get_table_columns("Employee"))
	col = lambda c, alias, blank="''": ("ifnull(e.`%s`, %s)" % (c, blank) if c in cols else blank) + " as " + alias
	rows = frappe.db.sql(
		"""select e.name, e.status, ifnull(e.cell_number, '') as cell, ifnull(u.mobile_no, '') as umob, %s, %s, %s, %s
		   from `tabEmployee` e left join `tabUser` u on u.name = e.user_id where e.name in %%(ids)s"""
		% (col("custom_dept_head_email", "head"), col("custom_project", "proj"), col("jew_location_optional", "lopt", "0"),
		   col("custom_face_self_register", "sr", "0")), {"ids": ids}, as_dict=True)
	locs = defaultdict(list)
	if frappe.db.table_exists("JEW Employee Location Assignment"):
		for emp, loc in frappe.db.sql(
			"""select a.employee, trim(l.location_name) from `tabJEW Employee Location Assignment` a
			   join `tabJEW Attendance Location` l on l.name = a.location
			   where a.is_active = 1 and l.is_active = 1 and a.employee in %(ids)s order by l.location_name""", {"ids": ids}):
			if loc and loc not in locs[emp]:
				locs[emp].append(loc)
	faces = _face_counts(list(ids))
	heads, projs = {}, {}
	for em in {str(r.head).strip().lower() for r in rows if r.head}:
		heads[em] = frappe.db.get_value("User", {"name": em}, "full_name") or frappe.db.get_value("User", {"email": em}, "full_name") or em
	pids = {r.proj for r in rows if r.proj}
	if pids:
		projs = dict(frappe.db.sql("select name, project_name from `tabProject` where name in %s", [tuple(pids)]))
	for r in rows:
		ok, pend = faces.get(r.name, (0, 0))
		out[r.name] = {"act": 1 if r.status == "Active" else 0, "face": "ok" if ok else ("pending" if pend else "none"),
		               "locs": locs.get(r.name, []), "lopt": cint(r.lopt), "sr": cint(r.sr),
		               "head": heads.get(str(r.head or "").strip().lower(), ""), "proj": projs.get(r.proj) or r.proj or "",
		               "mob": _norm_mobile(r.cell) or _norm_mobile(r.umob)}
	return out


def _setup_match(e, chip):
	"""Attendance report chips (page + Excel): active employees who cannot Mark In yet."""
	if chip not in ("face", "fpend", "loc"):
		return True
	if not e.get("act"):
		return False
	if chip == "face":
		return e.get("face") == "none"
	if chip == "fpend":
		return e.get("face") == "pending"
	return not e.get("locs") and not e.get("lopt")


@frappe.whitelist()
def get_wa_contact(employee=None):
	"""One employee for the WhatsApp box when the page has no row for them yet (Employee summary tab): name, mobile
	(Employee / User record), face / location state, last punch. Same scope as the page."""
	_require_access()
	if not employee or not frappe.db.exists("Employee", employee):
		frappe.throw(_("Employee not found."))
	sc = _scope()
	if sc is not None and employee not in sc:
		frappe.throw(_("This employee is not in your team."), frappe.PermissionError)
	e = frappe.db.get_value("Employee", employee, ["name", "employee_name", "department", "designation", "user_id"], as_dict=True)
	last = frappe.db.sql("select max(time) from `tabEmployee Checkin` where employee = %s", employee)[0][0]
	out = {"id": e.name, "name": str(e.employee_name or e.name).strip(), "dept": e.department or "", "desig": e.designation or "",
	       "login": 1 if e.user_id else 0, "last": str(getdate(last)) if last else None}
	out.update(_setup_info([employee]).get(employee) or {})
	return out


@frappe.whitelist(methods=["POST"])
def save_employee_mobile(employee=None, mobile=None):
	"""Store the mobile number typed in the WhatsApp box on the employee (Employee.cell_number), so it is there next time.
	HR / Admin for anyone, a Dept Head for their own team (same scope as the page)."""
	_require_access()
	if not employee or not frappe.db.exists("Employee", employee):
		frappe.throw(_("Employee not found."))
	sc = _scope()
	if sc is not None and employee not in sc:
		frappe.throw(_("This employee is not in your team."), frappe.PermissionError)
	num = _norm_mobile(mobile)
	if not num:
		frappe.throw(_("Enter a 10-digit mobile number."))
	old = frappe.db.get_value("Employee", employee, "cell_number") or ""
	if _norm_mobile(old) != num:
		frappe.db.set_value("Employee", employee, "cell_number", num)
		frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "Employee", "reference_name": employee,
		                "content": "Mobile number %s by %s from the Punch audit page (WhatsApp)" % ("changed" if old else "added", frappe.session.user)}
		               ).insert(ignore_permissions=True)
	return {"employee": employee, "mob": num}


WA_TEXT_MAX = 1500


@frappe.whitelist(methods=["POST"])
def send_wa_message(employee=None, mobile=None, text=None):
	"""Send the text typed in the WhatsApp box straight from the company WhatsApp number (the linked gateway on this server,
	the one the Daily Entry Report uses) to the employee. The number is the one on the Employee / User record; a number typed
	in the box is used only when the employee has none. Same scope as the page (HR / Admin: anyone, a Dept Head: their team).
	The gateway only sends text here, spaces the messages out and has a daily cap; every message is noted on the employee."""
	_require_access()
	if not employee or not frappe.db.exists("Employee", employee):
		frappe.throw(_("Employee not found."))
	sc = _scope()
	if sc is not None and employee not in sc:
		frappe.throw(_("This employee is not in your team."), frappe.PermissionError)
	text = (text or "").strip()
	if not text:
		frappe.throw(_("Write a message first."))
	if len(text) > WA_TEXT_MAX:
		frappe.throw(_("The message is too long (maximum {0} characters).").format(WA_TEXT_MAX))
	num = (_setup_info([employee]).get(employee) or {}).get("mob") or _norm_mobile(mobile)
	if not num:
		frappe.throw(_("This employee has no valid 10-digit mobile number."))
	conf = frappe.conf.get("daily_report_whatsapp") or {}
	if not conf.get("gateway") or not conf.get("token"):
		frappe.throw(_("WhatsApp sending is not set up on this site. Use Open WhatsApp instead."))
	if conf.get("hr_messages") is not None and not cint(conf.get("hr_messages")):
		frappe.throw(_("Sending WhatsApp from this page is switched off. Use Open WhatsApp instead."))
	import requests

	try:
		r = requests.post(str(conf["gateway"]).rstrip("/") + "/send_text", json={"to": "91" + num, "text": text},
		                  headers={"Authorization": "Bearer " + str(conf["token"])}, timeout=60)
	except requests.RequestException:
		frappe.log_error(title="Punch audit WhatsApp: gateway not reachable")
		frappe.throw(_("Could not reach the WhatsApp service. Use Open WhatsApp instead."))
	if r.status_code != 200:
		try:
			why = (r.json() or {}).get("error") or ""
		except ValueError:
			why = ""
		frappe.throw(_("The WhatsApp message was not sent: {0}").format(why or r.status_code))
	frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "Employee", "reference_name": employee,
	                "content": "WhatsApp message sent from the company number by %s (Punch audit page) to +91%s: %s" % (frappe.session.user, num, text[:300])}
	               ).insert(ignore_permissions=True)
	return {"employee": employee, "mob": num, "sent": 1}


@frappe.whitelist()
def get_live_check():
	"""Active employees the viewer may switch the live face check for: everyone for HR / Admin, the own team for a Dept Head."""
	_require_access()
	viewer = _viewer()
	if not frappe.db.has_column("Employee", LIVE_FLAG):
		return {"ready": False, "rows": [], "viewer": viewer}
	sc = _live_check_rights()
	if sc is False:
		return {"ready": True, "allowed": False, "rows": [], "viewer": viewer, "all": False}
	if sc is not None and not sc:
		return {"ready": True, "allowed": True, "rows": [], "viewer": viewer, "all": False}
	cond, args = "e.status = 'Active'", {}
	if sc is not None:
		cond += " and e.name in %(sc)s"
		args["sc"] = tuple(sc)
	rows = frappe.db.sql("""select e.name, e.employee_name, ifnull(e.department, '') dept, ifnull(e.designation, '') desig,
			ifnull(p.project_name, '') proj, ifnull(e.%s, 0) live, lower(trim(ifnull(e.custom_dept_head_email, ''))) head, ifnull(e.user_id, '') uid
			from `tabEmployee` e left join `tabProject` p on p.name = e.custom_project where %s order by e.employee_name""" % (LIVE_FLAG, cond), args, as_dict=True)
	faces = _face_counts([r.name for r in rows])
	heads = {}
	for em in {r.head for r in rows if r.head}:
		heads[em] = frappe.db.get_value("User", {"name": em}, "full_name") or frappe.db.get_value("User", {"email": em}, "full_name") or em
	own = frappe.db.get_value("Employee", {"user_id": frappe.session.user}, "name")
	out = []
	for r in rows:
		ok, pend = faces.get(r.name, (0, 0))
		out.append({"id": r.name, "name": r.employee_name or r.name, "dept": r.dept, "desig": r.desig, "proj": r.proj, "live": cint(r.live),
		            "face": "ok" if ok else ("pending" if pend else "none"), "head": heads.get(r.head, ""), "app": 1 if r.uid else 0,
		            "can": 0 if r.name == own else 1})
	return {"ready": True, "allowed": True, "rows": out, "viewer": viewer, "all": sc is None}


@frappe.whitelist(methods=["POST"])
def set_live_check(employee=None, enabled=None):
	"""Switch the live face check on / off for one employee. Takes effect from that person's next punch."""
	_require_access()
	if not frappe.db.has_column("Employee", LIVE_FLAG):
		frappe.throw(_("Live check is not set up on this site."))
	if not employee or not frappe.db.exists("Employee", employee):
		frappe.throw(_("Employee not found."))
	sc = _live_check_rights()
	if sc is False:
		frappe.throw(_("Only HR can switch the live face check."), frappe.PermissionError)
	if sc is not None and employee not in sc:
		frappe.throw(_("You can switch the live face check only for your own team."), frappe.PermissionError)
	if frappe.session.user != "Administrator" and employee == frappe.db.get_value("Employee", {"user_id": frappe.session.user}, "name"):
		frappe.throw(_("Your own live face check is switched by HR or your Dept Head."), frappe.PermissionError)
	on = 1 if cint(enabled) else 0
	if cint(frappe.db.get_value("Employee", employee, LIVE_FLAG)) != on:
		frappe.db.set_value("Employee", employee, LIVE_FLAG, on, update_modified=False)
		frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "Employee", "reference_name": employee,
		                "content": "Live face check turned %s by %s" % ("ON" if on else "OFF", frappe.session.user)}).insert(ignore_permissions=True)
		frappe.db.commit()
	return {"employee": employee, "live": on}

# ---- Time changed: punches whose time came from a phone clock that was set by hand (Settings -> Date & time).
# The app writes Mark IN / OUT with the PHONE time; the server time the punch really arrived is the checkin's creation.
TC_MIN_DIFF = 5        # minutes of phone-vs-server difference that count
TC_CLEAR_DIFF = 30     # from this many minutes a single punch is clearly a changed phone time
TC_LATE_GRACE = 15     # minutes after shift start that are not late


def _tc_time(v):
	from datetime import datetime as _dt, timedelta as _td
	if v is None:
		return None
	if isinstance(v, _td):
		s = int(v.total_seconds()) % 86400
		return _dt.min.replace(hour=s // 3600, minute=(s % 3600) // 60).time()
	return frappe.utils.get_time(v)


def _tc_mobile(*vals):
	for v in vals:
		d = re.sub(r"\D", "", re.sub(r"\.0+$", "", str(v or "").strip()))
		if len(d) > 10 and d.startswith("91"):
			d = d[-10:]
		if len(d) == 10 and d[0] in "6789":
			return d
	return ""


def _time_change_rows(f, t):
	from datetime import datetime as _dt
	sc = _scope()
	emps = {e.name: e for e in frappe.get_all("Employee", filters={"status": "Active"},   # 16 Dec 2026: Active only
	                                          fields=["name", "employee_name", "designation", "department", "custom_project", "cell_number",
	                                                  "user_id", "default_shift", "custom_dept_head_email"], limit_page_length=0)}
	projects = {p.name: p.project_name for p in frappe.get_all("Project", fields=["name", "project_name"])}
	shifts = {s.name: (_tc_time(s.start_time), _tc_time(s.end_time)) for s in frappe.get_all("Shift Type", fields=["name", "start_time", "end_time"])}
	for k, (st, en) in list(shifts.items()):
		if st and en and en <= st and en.hour < 12:   # e.g. "Site Time" 9:00 - 6:00 means 6:00 PM
			shifts[k] = (st, en.replace(hour=en.hour + 12))
	lo, hi = "%s 00:00:00" % f, "%s 00:00:00" % add_days(t, 1)
	rows = frappe.db.sql("""select name, employee, log_type, time, creation, owner, shift from `tabEmployee Checkin`
		where (creation >= %s and creation < %s) or (time >= %s and time < %s)""", (lo, hi, lo, hi), as_dict=True)
	out = {}
	for r in rows:
		e = emps.get(r.employee)
		if not e or not e.user_id or r.owner != e.user_id or (sc is not None and r.employee not in sc):
			continue   # only punches the employee made himself in the app
		diff = round((r.time - r.creation).total_seconds() / 60.0)
		date_changed = r.time.date() != r.creation.date()
		if abs(diff) < TC_MIN_DIFF and not date_changed:
			continue
		shift = r.shift or e.default_shift or ""
		st, en = shifts.get(shift, (None, None))
		real_t, shown_t = r.creation, r.time
		hidden = ""
		if date_changed:
			what = "Phone DATE changed: punch made on %s but shown as %s" % (real_t.strftime("%d-%m-%Y"), shown_t.strftime("%d-%m-%Y"))
			hidden = "date"
		elif r.log_type == "OUT" and diff > 0:
			end_dt = _dt.combine(real_t.date(), en) if en and st and en > st else None
			if end_dt and real_t < end_dt:
				early = round((end_dt - real_t).total_seconds() / 60.0)
				what = "Left %d min before shift end, OUT shown %d min later%s" % (early, diff, " (after shift end)" if shown_t >= end_dt else "")
				hidden = "out"
			else:
				what = "OUT shown %d min later than real" % diff
		elif r.log_type == "IN" and diff < 0:
			start_dt = _dt.combine(real_t.date(), st) if st else None
			late = round((real_t - start_dt).total_seconds() / 60.0) if start_dt else 0
			if start_dt and late > TC_LATE_GRACE:
				what = "Came %d min after shift start, IN shown %d min earlier%s" % (late, -diff, " (on time)" if (shown_t - start_dt).total_seconds() / 60.0 <= TC_LATE_GRACE else "")
				hidden = "in"
			else:
				what = "IN shown %d min earlier than real" % -diff
		else:
			what = "%s shown %d min %s than real (nothing gained)" % (r.log_type, abs(diff), "later" if diff > 0 else "earlier")
		x = out.get(r.employee)
		if not x:
			dh = (e.custom_dept_head_email or "").lower()
			x = out[r.employee] = {"id": r.employee, "name": e.employee_name, "desig": e.designation or "", "dept": e.department or "",
				"proj": projects.get(e.custom_project, e.custom_project or ""), "shift": shift,
				"shift_time": "%s - %s" % (st.strftime("%H:%M"), en.strftime("%H:%M")) if st and en else "",
				"head": (frappe.db.get_value("User", {"email": dh}, "full_name") if dh else "") or "",
				"mobile": _tc_mobile(e.cell_number, frappe.db.get_value("User", e.user_id, "mobile_no")), "punches": []}
		x["punches"].append({"date": str(real_t.date()), "type": r.log_type, "shown": str(shown_t), "real": str(real_t.replace(microsecond=0)),
			"diff": diff, "what": what, "hidden": hidden})
	res = []
	for x in out.values():
		p = sorted(x["punches"], key=lambda y: y["real"])
		x["punches"] = p
		x["n"] = len(p)
		x["out_hidden"] = sum(1 for y in p if y["hidden"] == "out")
		x["in_hidden"] = sum(1 for y in p if y["hidden"] == "in")
		x["date_changed"] = sum(1 for y in p if y["hidden"] == "date")
		x["max"] = max(abs(y["diff"]) for y in p)
		hid = x["out_hidden"] + x["in_hidden"] + x["date_changed"]
		x["level"] = "clear" if hid and any(abs(y["diff"]) >= TC_CLEAR_DIFF for y in p if y["hidden"]) else ("small" if hid else "nogain")
		res.append(x)
	order = {"clear": 0, "small": 1, "nogain": 2}
	res.sort(key=lambda x: (order[x["level"]], -(x["out_hidden"] + x["in_hidden"] + x["date_changed"]), -x["max"], x["name"]))
	return res


@frappe.whitelist()
def get_time_change(range=None, from_date=None, to_date=None):
	"""Employees who marked IN / OUT with a phone time set by hand: shown (phone) vs real (server) time of every such punch."""
	_require_access()
	f, t = _resolve_range(range, from_date, to_date)
	return {"rows": _time_change_rows(f, t), "range": {"from": str(f), "to": str(t)}, "all": _scope() is None,
	        "min_diff": TC_MIN_DIFF, "clear_diff": TC_CLEAR_DIFF}


@frappe.whitelist()
def export_time_change(range=None, from_date=None, to_date=None, filters=None):
	_require_access()
	f, t = _resolve_range(range, from_date, to_date)
	try:
		fl = json.loads(filters) if filters else {}
	except Exception:
		fl = {}
	q = str(fl.get("q") or "").strip().lower()
	lvl = fl.get("level") or "all"
	rows = [x for x in _time_change_rows(f, t) if (not q or q in x["name"].lower() or q in x["id"].lower())
	        and (not fl.get("dept") or x["dept"] == fl.get("dept")) and (not fl.get("proj") or x["proj"] == fl.get("proj"))
	        and (lvl == "all" or x["level"] == lvl)]
	LV = {"clear": "Clear - time changed to hide late / early", "small": "Small difference (5-29 min)", "nogain": "Time different, nothing hidden"}
	summ = [["Employee ID", "Employee", "Designation", "Project", "Department", "Department Head", "Mobile", "Shift", "Result",
	         "Punches with changed time", "Left early, OUT shown later", "Came late, IN shown earlier", "Phone date changed", "Biggest difference (min)"]]
	for x in rows:
		summ.append([x["id"], x["name"], x["desig"], x["proj"], x["dept"], x["head"], x["mobile"] or "Not in ERP", (x["shift"] + " " + x["shift_time"]).strip(),
		             LV[x["level"]], x["n"], x["out_hidden"], x["in_hidden"], x["date_changed"], x["max"]])
	sheets = [("Summary", summ, [13, 26, 20, 14, 18, 18, 13, 24, 34, 12, 12, 12, 10, 12], "C2")]
	used = {"Summary"}
	for x in rows:
		title = re.sub(r"[\\/*?:\[\]]", " ", x["name"])[:28].strip()
		base, k = title, 2
		while title in used:
			title = "%s %d" % (base[:26], k)
			k += 1
		used.add(title)
		data = [["Date", "Punch", "Shown time (phone)", "Real time (server)", "Difference (min)", "What happened"]]
		for p in x["punches"]:
			data.append([getdate(p["date"]), p["type"], get_datetime(p["shown"]).strftime("%d-%m-%Y %I:%M %p"), get_datetime(p["real"]).strftime("%d-%m-%Y %I:%M %p"), p["diff"], p["what"]])
		data += [[], ["Employee", x["name"]], ["Employee ID", x["id"]], ["Designation", x["desig"]], ["Project", x["proj"]], ["Department", x["dept"]],
		         ["Department Head", x["head"]], ["Mobile", x["mobile"] or "Not in ERP"], ["Shift", (x["shift"] + " " + x["shift_time"]).strip()],
		         ["Result", LV[x["level"]]], [], ["+ = shown later than real (leaving early hidden), - = shown earlier than real (coming late hidden)"]]
		sheets.append((title, data, [13, 8, 20, 20, 12, 70], "A2"))
	provide_binary_file("Time changed %s to %s" % (f, t), "xlsx", _xlsx_book(sheets))