"""HR Rules Center – the list of every HR rule (Phase 1).

One line per rule: key, head, sub-head, label, help, kind, default, legacy source, code location, levels, options, decision.
- kind:    int | float | check | select | text | time | date | json
- default: today's hardcoded value (the last fallback)
- legacy:  where the value lives today, read until the rule is saved in Settings:
           "conf:<site_config key>"  or  "single:<DocType>.<field>"
- levels:  where an override is allowed: "" = global only, "C" Company, "P" Project, "E" Employee (e.g. "CPE")
"""
from collections import OrderedDict, namedtuple

Rule = namedtuple("Rule", "key head sub label help kind default legacy source levels options decision")

HEADS = [
	{"id": "late", "label": "Late / early", "icon": "alarm"},
	{"id": "mark", "label": "Attendance marking", "icon": "check"},
	{"id": "sunday", "label": "Sunday / holidays", "icon": "calendar"},
	{"id": "leave", "label": "Leave", "icon": "sun"},
	{"id": "approval", "label": "Approval flow", "icon": "route"},
	{"id": "payroll", "label": "Payroll", "icon": "rupee"},
	{"id": "notify", "label": "Notifications", "icon": "bell"},
	{"id": "audit", "label": "Punch audit / face", "icon": "shield"},
	{"id": "project", "label": "Project / site rules", "icon": "building"},
	{"id": "worker", "label": "Worker attendance", "icon": "hard"},
	{"id": "advance", "label": "Advance salary", "icon": "wallet"},
]

LATE_ACTIONS = ["Half Day every time", "Half Day after monthly allowance", "Warning only"]

_R = []


def r(key, head, sub, label, help, kind, default, legacy=None, source="", levels="CPE", options=None, decision=""):
	_R.append(Rule(key, head, sub, label, help, kind, default, legacy, source, levels, options, decision))


# ---------------- Late / early ----------------
r("late.coming_action", "late", "Late coming (after policy grace)", "Action on late coming", "IN after shift start + policy grace", "select", "Half Day every time", source="api.py:911-928", options=LATE_ACTIONS, decision="Three late rules overlap – which to keep")
r("late.arrival_grace", "late", "Late arrival (strict rule)", "Late arrival grace (minutes)", "An IN this many minutes after shift start counts as one late day", "int", 15, source="api.py:88", decision="Punch audit uses 15, policy 10 – pick one")
r("late.arrival_allow", "late", "Late arrival (strict rule)", "Late days allowed per month", "This many late days are free; after that, Half Day", "int", 5, source="api.py:89")
r("late.arrival_interval", "late", "Late arrival (strict rule)", "Half Day every N late days", "Half Day on the first late day after the allowance, then every N late days", "int", 3, source="api.py:96")
r("late.arrival_waive", "late", "Late arrival (strict rule)", "Full hours waive lateness", "Late but worked full hours = no Half Day", "check", 1, source="api.py:933-944")
r("late.req_cap", "late", "Late / early requests", "Request limit per type (per month)", "Late Coming and Early Going requests allowed per month, each", "int", 2, source="api.py:80 · App.tsx:1959")
r("late.combined", "late", "Late / early requests", "Late + early total → Half Day", "At this many in a month, an approved request marks that day Half Day", "int", 5, source="api.py:72")
r("late.past", "late", "Late / early requests", "Back-dated requests allowed", "Late/early requests for past dates", "check", 0, source="api.py:7422")
r("late.approved_until", "late", "Approved late / early cut-offs", "Approved late valid until (HH:MM)", "An approved Late Coming request only covers an IN up to this time (blank = no limit). NP II and 6J: 11:00 today", "text", "", source="api.py:923-971 (jew_np2_6j_rules)", levels="CP")
r("late.approved_early_from", "late", "Approved late / early cut-offs", "Approved early valid from (HH:MM)", "An approved Early Going request only covers an OUT from this time (blank = no limit). NP II and 6J: 17:00 today", "text", "", source="api.py:923-971 (jew_np2_6j_rules)", levels="CP")
r("late.festival_cutoff", "late", "Festival days", "Festival day OUT cut-off", "An OUT at or after this time is not early going (IT department has its own time)", "time", "17:00:00", source="api.py:735")

# ---------------- Attendance marking ----------------
r("mark.missing_out", "mark", "Missing punches", "When OUT is missing", "A day with only an IN", "select", "Regularization Required", source="api.py:978", options=["Regularization Required", "Half Day", "Absent"])
r("mark.in_only", "mark", "Missing punches", "IN-only day (nightly job)", "The docstring says Present + Missing Mark Out; the code does nothing", "select", "Nothing (as today)", source="api.py:1257-1266", options=["Nothing (as today)", "Present + Missing Mark Out", "Half Day"], decision="What should happen")
r("mark.lookback", "mark", "Nightly reconcile and auto Absent", "Look-back days", "The nightly job builds attendance this many days back", "int", 30, source="api.py:1209", levels="")
r("mark.auto_absent", "mark", "Nightly reconcile and auto Absent", "Auto Absent", "A past working day with no punch or leave becomes Absent", "check", 1, source="api.py:1163-1206")
r("mark.holiday_src", "mark", "Nightly reconcile and auto Absent", "Holiday list for auto Absent", "Which list decides whether the day was a holiday", "select", "Company default", source="api.py:1157", options=["Company default", "Employee holiday list", "Site Sunday list"], decision="Site staff may be marked Absent wrongly")
r("mark.radius", "mark", "Location", "Default geofence radius (m)", "Used when the location / assignment has no radius", "int", 100, source="attendance_fields.py:105")
r("mark.location_optional", "mark", "Location", "Location not required", "Punch allowed without being inside an attendance location (14 employees today, Employee checkbox)", "check", 0, source="Employee.jew_location_optional")
r("mark.hod_max_radius", "mark", "Location", "Largest radius a Dept Head can set (m)", "Locations screen: a Department Head can change his staff's radius (or assign a location) only up to this. HR / Admin have no limit. Lowest allowed radius is 20 m", "int", 100, source="api.py set_employee_location_radius / assign_employee_location", levels="C")
r("mark.manual_window", "mark", "Manual changes and regularization", "Manual change window", "Which months can be changed", "select", "Current + previous month", source="api.py:2258-2389", options=["Current month only", "Current + previous month", "Until salary slip"])
r("mark.always_present", "mark", "Manual changes and regularization", "Regularization = always Present", "Half Day / late / early decisions also become Present", "check", 1, legacy="conf:jew_regularization_always_present", source="site_config jew_regularization_always_present")
r("mark.server_time", "mark", "Punch time and GPS", "Punch time = server time", "On = the punch is saved with the server's clock; the phone's clock is kept only in Punch audit", "check", 1, source="api.py mark_attendance", levels="")
r("mark.phone_time_max", "mark", "Punch time and GPS", "Block punch when phone time is off by (minutes)", "Phone date / time this far from the server = punch refused with a warning (0 = do not block)", "int", 5, source="api.py PHONE_TIME_MAX_DIFF_SECONDS", levels="")
r("mark.mock_gps", "mark", "Punch time and GPS", "Fake (mock) GPS", "Block = refuse a punch whose GPS is the exact same point as on another day with a tiny accuracy (fake-location apps). Flag only = shown in Punch audit", "select", "Block", source="api.py _mock_gps_reason", options=["Block", "Flag only"])
r("mark.device_days", "mark", "Punch time and GPS", "One phone = one employee (days)", "A phone another employee punched from in this many days cannot punch for someone else (0 = off). Set 0 for one employee to allow a shared phone", "int", 30, source="api.py _device_other_employee")
r("mark.od_office", "mark", "Manual changes and regularization", "Half-day OD + office minimum hours", "This many office hours = Present", "float", 2, source="api.py:749")
r("mark.phone_binding", "mark", "Punch time and GPS", "Phone binding (only the registered phone)", "On = every employee punches only from his registered phone (bound automatically the first time). Any other phone is refused and a request goes to the Dept Head (Admin > Phone approvals) and HR by mail. Off for an employee = any phone (one phone = one employee still applies)", "check", 1, source="api.py _phone_check")
r("mark.phone_login_lock", "mark", "Punch time and GPS", "Login only on the registered phone", "On = the app cannot be logged in on another employee's registered phone (everybody), nor on any phone / browser other than the employee's own registered phone (incognito, another browser, cleared app) - a new-phone request goes to the Dept Head + HR. Dept Heads, HR, admins and System Managers may still log in elsewhere (laptop approvals); their punches still need their registered phone", "check", 1, source="api.py _login_phone_block")
r("mark.min_out_minutes", "mark", "Punch time and GPS", "Mark Out only after (minutes from Mark In)", "Mark Out is refused until this many minutes after the Mark In it closes (stops marking IN and OUT together). 0 = off", "int", 30, source="api.py mark_attendance (MIN_OUT_MINUTES)")
# 24 Dec 2026: for an employee whose phone's front camera does not work. Set per Employee with an override.
r("mark.back_camera", "mark", "Camera", "Back camera allowed for attendance",
  "On = this employee's attendance screen opens the phone's back camera and shows a Front / Back choice. Face match, blink check, "
  "GPS and registered phone stay the same. Somebody else can hold the phone, so switch it on only for the employee who needs it", "check", 0,
  source="api.py get_today_attendance_status (back_camera) · App.tsx Attendance")
# 9 Dec 2026: staff on rotating 3 shifts (WTP pump / dosing operators). Set per Employee (or Project / Company) with an override.
SHIFT_WORK_OPTIONS = ["Normal (office timing)", "Shift duty - 1 IN/OUT a day", "Shift duty - 2 IN/OUT a day"]
r("mark.shift_work", "mark", "Shift duty (rotating shifts)", "Shift duty: Mark In / Mark Out per day",
  "Normal = office staff: one Mark In and one Mark Out a day, checked against the office shift (late / early). "
  "Shift duty = staff on rotating shifts (e.g. WTP pump / dosing operators): a night shift's Mark Out next morning closes the night's Mark In "
  "and counts for the day the shift started; office timing (late / early) is not checked; the day is Present when the hours of all its shifts "
  "reach 'Shift duty: Present when the day's duty adds up to' (8 h, no break taken off, less the policy's logout grace), Half Day from the "
  "policy's Half Day hours, otherwise HR reviews it (Short Hours). "
  "'2 IN/OUT a day' also allows a second Mark In and Mark Out on the same day",
  "select", "Normal (office timing)", source="api.py _shift_pairs / _shift_state / _shift_after_out", options=SHIFT_WORK_OPTIONS)
r("mark.night_out_hours", "mark", "Shift duty (rotating shifts)", "Night shift: Mark Out allowed up to (hours after Mark In)",
  "Shift duty staff only. A Mark In from the previous day stays open for Mark Out this many hours (1 to 20); after that it is a missed "
  "Mark Out and a new day starts with Mark In", "int", 14, source="api.py _night_out_hours")
# 16 Dec 2026: WTP NP II pump operators, valvemen and guards - 8 hours of duty any time in the day, in one or two shifts.
r("mark.shift_full_hours", "mark", "Shift duty (rotating shifts)", "Shift duty: Present when the day's duty adds up to (hours)",
  "Shift duty staff only. All Mark In -> Mark Out shifts that start in the day are added up (a night shift's Mark Out next morning "
  "counts for the night it started); no break is taken off. Reaching this many hours (less the shift policy's logout grace) = Present, "
  "never Half Day or Absent - e.g. 3 h + 5 h in two shifts, or one 8 h night shift. Less = Half Day from the policy's Half Day hours, "
  "otherwise HR reviews it (Short Hours). 1 to 24", "int", 8, source="api.py _shift_full_hours / _shift_policy_result")

# ---------------- Sunday / holidays ----------------
r("sun.default", "sunday", "Sunday default Present", "Sunday default Present", "A past Sunday with no record becomes Present", "check", 0, legacy="conf:jew_sunday_default_present", source="site_config jew_sunday_default_present")
r("sun.lookback", "sunday", "Sunday default Present", "Sundays look-back (days)", "Sundays within this many days", "int", 14, source="api.py:2093", levels="")
r("sun.from", "sunday", "Sunday default Present", "Sunday rule effective from", "Applies to Sundays after this date", "date", "2026-11-22", legacy="conf:jew_sunday_rule_from", source="site_config jew_sunday_rule_from", decision="Two different defaults in code")
r("sun.holiday_list", "sunday", "Sunday default Present", "Holiday list", "Which holiday list decides Sundays and holidays (blank = company default). Site staff get the site list today", "text", "", source="site_config jew_site_sunday_holiday_list · api.py:2048-2065", levels="CP")
r("sun.four", "sunday", "Four-Sunday absent rule", "Four-Sunday rule", "4 consecutive Sundays with absences around them → Absent", "check", 1, source="api.py:2144")
r("sun.mode", "sunday", "Four-Sunday absent rule", "How to count", "Both = Saturday AND Monday absent; Any = either one", "select", "Both", legacy="conf:jew_sunday_absent_mode", source="site_config jew_sunday_absent_mode · api.py:2164", options=["Both", "Any"])
r("sun.nhd", "sunday", "National Holiday Duty", "NHD pay multiplier", "Pay for duty on a national holiday", "float", 2, source="api.py:1998", levels="CP")
r("sun.nhd_site", "sunday", "National Holiday Duty", "NHD site", "Which site / town", "text", "Tikamgarh (NP2)", source="api.py:1961-1988", levels="CP")

# ---------------- Leave ----------------
r("leave.cl_cap", "leave", "CL / PL", "Max CL per month", "No more than this many CL days in a calendar month", "float", 2, source="api.py:67 · App.tsx:255")
r("leave.paid", "leave", "CL / PL", "Paid leave types in payroll", "All other leave is unpaid (LWP)", "text", "Casual Leave, Privilege Leave", source="ABSS:11-12", levels="C", decision="Keep Sick Leave unpaid?")
r("leave.pending", "leave", "CL / PL", "Pending leave reduces balance", "Unapproved leave is also deducted from the shown balance", "check", 0, legacy="conf:jew_pending_leave_counts", source="site_config jew_pending_leave_counts")
r("leave.hide_balance", "leave", "CL / PL", "Hide leave balance in the app", "Employees do not see their balance (NP II and 6J today)", "check", 0, source="api.py:1364 (jew_np2_6j_rules)", levels="CP")
r("leave.backdate", "leave", "Back-dating and form", "Back-dated leave (days)", "Leave can be applied this many days in the past", "int", 7, source="api.py:101 · App.tsx:1606")
r("leave.reason", "leave", "Back-dating and form", "Reason required", "On the leave form", "check", 1, source="api.py:4899", levels="")
r("leave.bday_on", "leave", "Birthday policy", "Birthday policy on", "Credit leave on the employee's birthday", "check", 0, legacy="conf:jew_hrms_birthday_policy", source="site_config jew_hrms_birthday_policy", levels="C")
r("leave.bday", "leave", "Birthday policy", "Birthday credit (days)", "Days credited on a birthday", "float", 0.5, source="birthday_policy.py:25", levels="C")
r("leave.bday_from", "leave", "Birthday policy", "Policy effective from", "Policy start date", "date", "2026-11-01", source="birthday_policy.py:26", levels="C")
r("leave.bday_valid", "leave", "Birthday policy", "Credit valid until", "After the birthday", "select", "End of next month", source="birthday_policy.py:42-51", levels="C", options=["Same month", "End of next month", "3 months"])

# ---------------- Approval flow ----------------
r("appr.od_half_leave", "approval", "On Duty", "On Duty on a half-day leave day (other half)", "On = an employee with an APPROVED half-day leave can still request On Duty for the OTHER half of that day (a half-day duty for the other half, or a Particular Time duty). The day stays Half Day with the leave; the duty is recorded and approved as usual. Off = HRMS's own rule: no On Duty at all on a leave day", "check", 1, source="api.py _od_on_half_leave_ok")
r("appr.stages", "approval", "Leave stages", "Leave approval stages", "Order (approval chains become their own setting in Phase 7)", "text", "Dept Head → MD → HR", source="api.py:3066-3095", levels="")
r("appr.skip_md", "approval", "Leave stages", "Skip MD for same-day / back-dated leave", "Straight to HR after the Dept Head", "check", 1, source="api.py:3013")
r("appr.md", "approval", "Leave stages", "MD user", "MD stage of leave", "text", "", legacy="single:HR Settings.custom_leave_md_user", source="HR Settings custom_leave_md_user", levels="C")
r("appr.hr", "approval", "Leave stages", "HR user", "HR stage of leave", "text", "", legacy="single:HR Settings.custom_leave_hr_user", source="HR Settings custom_leave_hr_user", levels="C")
r("appr.remind", "approval", "Reminders and links", "Reminder every (days)", "Pending requests are never auto-approved", "int", 3, source="api.py:62", levels="")
r("appr.link", "approval", "Reminders and links", "Email approval link valid for (days)", "Leave / late-early / OD", "int", 3, source="api.py:64", levels="")
r("appr.cancel_link", "approval", "Reminders and links", "Cancellation link valid for (days)", "", "int", 7, source="api.py:65", levels="")
# 10 Dec 2026: on for the Indore Office project (Project override)
r("appr.day_decision_hr", "approval", "Dept Head marks the day", "Dept Head's Present / Half Day / Absent choice goes to HR",
  "On a Leave, Late Coming / Early Going or On Duty request the Department Head can mark the day(s) Present, Half Day, Absent, "
  "Late Coming or Early Going instead of Approve. Off = that choice is final. On = it goes to HR (never MD), and HR decides "
  "with the same choices", "check", 0, source="api.py decide_request_day / _day_decision_to_hr")
r("appr.od_approvers", "approval", "People named in site_config today", "On Duty approvers for NP II / 6J", "One-step approvers of every NP II / 6J On Duty request (Bharat Jha today)", "json", "[]", legacy="conf:jew_od_approvers", source="site_config jew_od_approvers · api.py:6855-6884", levels="")
r("appr.project_editors", "approval", "People named in site_config today", "Whole-project attendance editors", "These users see and edit attendance of the whole NP II + 6J project", "json", "[]", legacy="conf:jew_project_attendance_editors", source="site_config jew_project_attendance_editors · api.py:2224", levels="")
r("appr.hod_projects", "approval", "People named in site_config today", "Project lock per user", "{user: [projects]} – punch audit, face approval and HOD scope limited to these projects", "json", "{}", legacy="conf:jew_punch_audit_user_projects", source="site_config jew_punch_audit_user_projects · api.py:208-247", levels="")
r("appr.sole", "approval", "People named in site_config today", "Sole approver per employee", "{employee: approver} – one final approver for every request of that employee", "json", "{}", legacy="conf:jew_sole_approver", source="site_config jew_sole_approver · api.py:3043-3063", levels="")
r("appr.od_special", "approval", "People named in site_config today", "Final On Duty approver for 5 named employees", "Hardcoded list of 5 employee IDs → Sunil Surana", "text", "Sunil Surana (5 employees)", source="api.py:6841-6842", levels="", decision="Move to approval chain")

# ---------------- Payroll ----------------
r("pay.basis", "payroll", "Working and paid days", "Working days basis", "How days are counted for salary", "select", "Calendar days (holidays paid)", source="ABSS:325", levels="C", options=["Calendar days (holidays paid)", "Fixed 26 days", "Calendar minus weekly offs"])
r("pay.status", "payroll", "Working and paid days", "Paid statuses", "Which attendance statuses are paid", "text", "Present, Half Day (½)", source="ABSS:334-342", levels="C", decision="Is WFH paid?")
r("pay.auto", "payroll", "Working and paid days", "Automatic salary slips", "On the last day of the month", "check", 1, source="api.py:6330", levels="C")
r("pay.full", "payroll", "Components", "Components paid in full", "Not prorated", "text", "Tiffin Allowance", source="api.py:6452 · ABSS:274", levels="C")
r("pay.pt", "payroll", "Components", "Professional Tax slabs", "Gross from / to → PT, March amount (today a formula run through eval)", "json", "[[0,18750,0,0],[18751,25000,125,125],[25001,33333,167,167],[33334,null,208,212]]", source="api.py:6639", levels="C")

# ---------------- Notifications ----------------
r("n.sender", "notify", "Sender and failover", "Sender email account", "Leave / HR emails", "text", "HRMS", source="api.py:3361", levels="")
r("n.failover", "notify", "Sender and failover", "Failover accounts", "Switch account when the sending limit is hit", "json", "[]", legacy="conf:jew_smtp_failover", source="site_config jew_smtp_failover", levels="")
r("n.cool", "notify", "Sender and failover", "Failover cool-down (minutes)", "", "int", 60, source="email_failover.py:28", levels="")
r("n.daily_time", "notify", "Daily and HR notices", "Daily staff report time", "", "time", "10:00:00", source="hooks.py:222", levels="")
r("n.daily_emp", "notify", "Daily and HR notices", "Daily report employees (IDs)", "JSON list of employee IDs in the 10:00 staff report (26 today)", "json", "[]", source="api.py:7917-7996", levels="", decision="Use a filter (project / department)?")
r("n.daily_to", "notify", "Daily and HR notices", "Daily report recipients (emails)", "JSON list of email addresses", "json", "[]", source="api.py:7948", levels="")
r("n.bday", "notify", "Daily and HR notices", "Birthday notice recipients (emails)", "JSON list of email addresses", "json", "[]", source="api.py:8091", levels="")
r("n.failed", "notify", "Daily and HR notices", "Failed email alert every (minutes)", "To System Managers", "int", 15, source="hooks.py:220", levels="")
r("n.proj_mail", "notify", "Project daily email", "Project daily attendance mail", "[{project, recipients}] – sent at 14:00 by a Server Script", "json", "[]", legacy="conf:jew_project_daily_mail", source="site_config jew_project_daily_mail", levels="")

# ---------------- Punch audit / face ----------------
r("a.tol", "audit", "Face and liveness", "Face match tolerance", "Lower = stricter (code default 0.55)", "float", 0.55, legacy="conf:jew_hrms_face_tolerance", source="face_service.py:11", levels="")
r("a.passive", "audit", "Face and liveness", "Passive liveness score minimum", "Below this = not live", "float", 1.0, legacy="conf:jew_hrms_liveness_passive_min", source="site_config jew_hrms_liveness_passive_min", levels="")
r("a.live_heads", "audit", "Face and liveness", "Live face check reviewers (Dept Head side)", "", "json", "[]", legacy="conf:jew_hrms_live_check_heads", source="site_config jew_hrms_live_check_heads", levels="")
r("a.live_hr", "audit", "Face and liveness", "Live face check reviewers (HR side)", "", "json", "[]", legacy="conf:jew_hrms_live_check_hr", source="site_config jew_hrms_live_check_hr", levels="")
r("audit.live_check", "audit", "Face and liveness", "Live face check (blink) for everyone", "On = every employee does the live face scan (blink) on Mark In / Mark Out. Off = only employees ticked in Punch audit > Live check", "check", 0, source="liveness_service.rule_on · Employee.custom_live_face_check")
r("audit.flash_check", "audit", "Face and liveness", "Screen colour check (stops video / screen replay)", "After the live scan the screen glows 3 random colours. A real face reflects them; a video played on another phone or laptop does not. Off / Flag only (written to the liveness log) / Block (punch refused)", "select", "Off", source="liveness_active.flash_mode", options=["Off", "Flag only", "Block"])
# 10 Dec 2026: Vishnu Dangi's IN was marked on his phone with Vinayak Badodiya's face (0.57 to Vishnu, 0.27 to Vinayak)
r("a.lookalike", "audit", "Face and liveness", "Someone else's face (look-alike check)", "Every punch face is also compared with the registered faces of all active employees. When it is clearly closer to ANOTHER employee than to the one punching (by the gap below): Block = punch refused, Flag only = punch allowed; the Dept Head is alerted in both. Off = not checked (e.g. twins: set Off for that employee)", "select", "Block", source="api.py _lookalike_other / mark_attendance", options=["Block", "Flag only", "Off"])
r("a.lookalike_gap", "audit", "Face and liveness", "Look-alike gap", "How much closer (face distance) another employee's face must be than the employee's own before the look-alike check acts. Higher = fewer stops", "float", 0.15, source="api.py _lookalike_other", levels="")
# 10 Dec 2026: strict identity with OpenCV SFace (sface_service.py)
r("a.face_engine", "audit", "Face and liveness", "Face check engine", "SFace strict = the punch face must match the logged-in employee (SFace) AND he must be the best match among ALL registered faces, else the punch is refused (someone else's face is mailed to the Dept Head + HR). dlib (old) = the earlier check (limit + look-alike). Set dlib (old) for one employee if SFace keeps refusing him", "select", "SFace strict", source="sface_service.identify / api.mark_attendance", options=["SFace strict", "dlib (old)"])
r("a.require_guided_scan", "audit", "Face and liveness", "Attendance only with the guided live scan", "On = a punch needs the guided live scan with the BLINK NOW signal; the plain film scan (the app's old fallback when the guided check could not start - a printed photo passed through it on 10 Dec 2026) is refused and the app asks to try again. Switch off for ONE employee only if their phone can never run the guided check", "check", 1, source="liveness_active.require_guided")
r("a.sface_other_min", "audit", "Face and liveness", "Someone else's face - lowest match", "A punch is refused as 'someone else's face' only when the other employee's SFace similarity is at least this (and clearly ahead, see the next rule). Real proxy tries seen: 0.59-0.83", "float", 0.50, source="sface_service.SFACE_OTHER_MIN", levels="")
r("a.sface_other_margin", "audit", "Face and liveness", "Someone else's face - clear lead", "The other employee's similarity must beat the employee's own by at least this much; a close call (e.g. 0.47 vs 0.41 in a dark scan) is accepted when the own face still matches", "float", 0.10, source="sface_service.SFACE_OTHER_MARGIN", levels="")
r("a.sface_min", "audit", "Face and liveness", "SFace match limit (similarity)", "Lowest SFace similarity with the employee's own registered face that counts as a match (OpenCV's own value 0.363; higher = stricter)", "float", 0.363, source="sface_service.SFACE_MIN", levels="")
# 10 Dec 2026: anti-fraud Phase 1
r("audit.fraud_mail", "audit", "Fraud mail", "Mail Dept Head + HR on caught tries", "Every caught bogus try mails the employee's Dept Head and HR with the scan photo, once a day per employee and kind. All catches = someone else's face, fake GPS, another employee's phone, live-scan lock-out (blink signal missed again and again), face far from the employee's usual, face already registered on another employee. Serious only = the first three + duplicate face. Off = no mail", "select", "All catches", source="api.py _fraud_alert", options=["All catches", "Serious only", "Off"], levels="")
r("a.dup_face_block", "audit", "Fraud mail", "Registration: same face on another employee - refuse below", "A face being registered that is this close (face distance) to another active employee's registered face is refused (same person on two records / registering for someone else)", "float", 0.35, source="api.py _duplicate_face", levels="")
r("a.dup_face_flag", "audit", "Fraud mail", "Registration: same face on another employee - mail below", "Closer than this (but not refused) = registration allowed, Dept Head + HR mailed to check in person", "float", 0.42, source="api.py _duplicate_face", levels="")
r("a.screen_score", "audit", "Flags", "Photo / screen suspect: face score below", "Punch audit flags a punch whose live-scan face score (photo / video check) is below this. Real faces usually score above 1. Report only, never blocks", "float", 0, source="punch_audit.py _compute_flags", levels="")
r("a.flash_delta", "audit", "Face and liveness", "Screen colour check sensitivity", "Smallest colour change on the face that counts as a real face (higher = stricter)", "float", 0.01, source="liveness_active._flash_check", levels="")
r("a.mock_acc", "audit", "Flags", "Mock GPS accuracy limit (m)", "A GPS point repeated exactly on another day with accuracy at or below this is fake GPS (blocked / flagged)", "float", 3, source="api.py _mock_gps_reason · punch_audit.py", levels="")
r("a.mock_hard", "audit", "Flags", "Fake GPS: block accuracy at or below (m)", "Fake-location apps send an accuracy of 1 m; real phones report a few metres or more. A punch with accuracy at or below this is refused (0 = off)", "float", 1, source="api.py _mock_gps_reason", levels="CPE")
r("a.speed", "audit", "Flags", "Too-fast travel (km/h)", "Two punches of one employee more than 5 km apart, faster than this speed, are flagged", "int", 150, source="punch_audit.py _compute_flags", levels="")
r("a.drift", "audit", "Flags", "Phone clock difference (warning / serious)", "Difference between phone and server time", "text", "120 s / 600 s", source="punch_audit.py:43-44", levels="")
r("a.centre", "audit", "Flags", "Too close to centre (m)", "Median of the last 6 punches", "float", 3, source="punch_audit.py:46", levels="")
r("a.newdev", "audit", "Flags", "New device look-back (days)", "Compared with the most used device over this many days", "int", 60, source="punch_audit.py:49", levels="")
r("a.ret", "audit", "Photos and range", "Photo retention (days)", "", "int", 90, source="punch_audit.py:54", levels="")
r("a.range", "audit", "Photos and range", "Maximum custom date range (days)", "", "int", 92, source="punch_audit.py:51", levels="")
r("a.depth", "audit", "Photos and range", "Dept Head team depth", "How many levels down (attendance uses 6, punch audit 4, approvals 1)", "int", 4, source="punch_audit.py:98-116", levels="")

# ---------------- Project / site rules ----------------
r("proj.np26", "project", "NP II / 6J rule set", "NP II / 6J special rules on", "Switches on: approved late till 11:00 / early from 17:00, hidden leave balance, one-step On Duty, site Sunday list, NHD", "check", 0, legacy="conf:jew_np2_6j_rules", source="site_config jew_np2_6j_rules · api.py:1905-1988", levels="")
r("proj.np26_projects", "project", "NP II / 6J rule set", "Projects that count as NP II / 6J", "Site Project names hardcoded in code", "text", "MPJNM - NP - II, MPUSIP - 6J", source="api.py:1909", levels="", decision="Link Project ↔ Site Project")
r("proj.nhd_roles", "project", "NP II / 6J rule set", "NHD eligible designations", "Designation keywords for National Holiday Duty", "text", "pump operator, valveman, guard, dosing operator, water supply", source="api.py:1961", levels="P")

# ---------------- Worker attendance ----------------
r("w.day", "worker", "Day and overtime", "Paid day hours", "Overtime starts after this", "float", 8, source="overtime_v3.py:26", levels="CP")
r("w.otmin", "worker", "Day and overtime", "Minimum overtime (minutes)", "Less than this is not counted", "int", 30, source="overtime_v3.py:37", levels="CP")
r("w.otdiv", "worker", "Day and overtime", "Overtime hour rate = day pay ÷", "", "int", 8, source="overtime_v3.py:28", levels="C")
r("w.mdiv", "worker", "Day and overtime", "Monthly worker day rate = salary ÷", "", "int", 26, source="payroll_v1.py:32", levels="C")
r("w.hd", "worker", "Half day", "Half day below (hours)", "Fewer hours than this = half day", "float", 5, source="daily_report_v7.py:25", levels="CP")
r("w.hdm", "worker", "Half day", "Half-day method", "The phone and the desk use different rules today", "select", "By hours (desk)", source="payroll_v5 / payroll_v7", levels="C", options=["By hours (desk)", "By lunch mark (phone)"], decision="Pick one rule")
r("w.add", "worker", "Manual entry", "Manual attendance allowed at centres", "", "json", "[]", legacy="conf:face_attendance_add_centres", source="site_config face_attendance_add_centres", levels="")
r("w.appr", "worker", "Manual entry", "HR approval required at centres", "", "json", "[]", legacy="conf:face_attendance_approval_centres", source="site_config face_attendance_approval_centres", levels="")
r("w.hr_appr", "worker", "Manual entry", "Worker HR approvers", "", "json", "[]", legacy="conf:face_attendance_hr_approver", source="site_config face_attendance_hr_approver", levels="")
r("w.report_to", "worker", "Manual entry", "Worker daily report recipients", "", "json", "[]", legacy="conf:face_attendance_daily_report_to", source="site_config face_attendance_daily_report_to", levels="")
r("w.linkexp", "worker", "Manual entry", "Approval link expiry (days, 0 = never)", "Today the link never expires and needs no login", "int", 0, source="approval_v1.py", levels="", decision="Add an expiry and login?")
r("w.early", "worker", "Scan guards", "Early logout question within (minutes)", "", "int", 30, source="scan_v5.py:28", levels="CP")
r("w.gap", "worker", "Scan guards", "Re-scan gap (minutes)", "", "int", 2, source="face_attendance api.py:16", levels="CP")

# ---------------- Advance salary ----------------
r("adv.max", "advance", "Limits and recovery", "Maximum advance (0 = no limit)", "", "int", 0, source="salary_recovery.py:71-78", levels="C")
r("adv.inst", "advance", "Limits and recovery", "Maximum instalments (0 = no limit)", "", "int", 0, source="salary_recovery.py:68-98", levels="C")
r("adv.path", "advance", "Limits and recovery", "Recovered through", "Six or more recovery paths exist today", "select", "Staff salary slip", source="dux_advance_salary + face_attendance", levels="C", options=["Staff salary slip", "Worker payroll", "Wages payment"], decision="Prevent double recovery")

REGISTRY = OrderedDict((x.key, x) for x in _R)

# Rules the HRMS code reads through rules.get() (when site_config "jew_hr_rules_live" is 1). Phase 2, round 1.
WIRED = {
	# round 1
	"leave.cl_cap", "leave.backdate", "late.req_cap", "late.combined", "appr.remind", "appr.link", "appr.cancel_link",
	# round 2
	"late.arrival_grace", "late.arrival_allow", "late.arrival_interval", "late.approved_until", "late.approved_early_from",
	"mark.od_office", "mark.lookback", "mark.always_present", "sun.default", "sun.from", "sun.mode", "sun.lookback",
	"leave.pending", "leave.bday_on", "leave.bday", "leave.bday_from", "appr.od_approvers", "appr.project_editors",
	"appr.sole", "appr.hod_projects", "proj.np26", "a.tol", "n.failover", "a.centre", "a.newdev", "a.range", "a.depth",
	# round 3
	"pay.pt", "pay.full", "n.daily_emp", "n.daily_to", "n.bday",
	# round 4 – worker attendance (face_attendance) and advance salary (dux_advance_salary)
	"w.day", "w.otmin", "w.otdiv", "w.mdiv", "w.hd", "w.early", "w.gap", "w.add", "w.appr", "w.hr_appr", "w.report_to",
	"adv.max", "adv.inst",
	# round 5 – punch security
	"mark.server_time", "mark.phone_time_max", "mark.mock_gps", "audit.live_check", "a.mock_acc", "a.speed",
	"a.mock_hard", "mark.device_days",
	# round 6 – screen colour check
	"audit.flash_check", "a.flash_delta", "a.screen_score",
	# round 7 – shift duty (rotating shifts, 9 Dec 2026)
	"mark.shift_work", "mark.night_out_hours",
	# round 8 – Dept Head marks the day (10 Dec 2026)
	"appr.day_decision_hr",
	# round 9 – someone else's face (look-alike check, 10 Dec 2026)
	"a.lookalike", "a.lookalike_gap",
	# round 10 – anti-fraud Phase 1 (10 Dec 2026)
	"audit.fraud_mail", "a.dup_face_block", "a.dup_face_flag", "mark.min_out_minutes",
	# round 11 – phone binding (10 Dec 2026)
	"mark.phone_binding",
	# round 12 – SFace strict identity (10 Dec 2026)
	"a.face_engine", "a.sface_min", "a.sface_other_min", "a.sface_other_margin",
	# round 13 – login lock (10 Dec 2026)
	"mark.phone_login_lock",
	# round 14 – no plain film scan for attendance (10 Dec 2026)
	"a.require_guided_scan",
	# round 16 - On Duty on a half-day leave day, other half (15 Dec 2026)
	"appr.od_half_leave",
	# round 17 – Dept Head radius limit on the Locations screen (15 Dec 2026)
	"mark.hod_max_radius",
	# round 18 – shift duty: 8 hours in the day = Present, no break taken off (16 Dec 2026)
	"mark.shift_full_hours",
}
