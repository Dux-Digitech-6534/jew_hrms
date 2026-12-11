"""ACTIVE liveness: challenge-response, verified entirely on the SERVER.

A photo, a gallery picture or a still on another phone cannot turn its head or blink on demand. The
attendance screen therefore asks the person to do 1-3 RANDOM actions (turn left / turn right / blink) while
the app films a short burst of frames; the server checks the burst with dlib face landmarks.

Layers that make this hard to beat (all enforced here, none trusted from the client):
  1. Random challenge  - steps are drawn server-side per attempt, so a pre-recorded video of "turn left" is
                          useless when this attempt asks "blink then turn right". Every challenge contains at
                          least one head TURN (a still picture can never turn, whatever noise it has).
  2. Single-use token  - bound to the employee and scope, expires in CHALLENGE_TTL seconds, deleted on first
                          use even if the attempt fails -> a captured burst cannot be replayed.
  3. Server-side check - head-turn is measured as nose-position ratio between the jaw edges (a FLAT picture,
                          even if tilted or moved, does not change it like a real 3-D head does); blink is
                          eye-aspect-ratio drop and recovery. The client only supplies raw frames.
  4. Face-swap defence - the frontal frame used for the face MATCH is picked by the server from the burst, and
                          a late frontal frame must be the same person (stops "photo for the first second,
                          live friend for the action").
  5. One face only, steady tracking, enough frames, bounded payload.
  6. Lock-out          - repeated failures lock the employee out for a few minutes (brute-force a photo).
  7. Passive MiniFASNet score is still computed and logged on the chosen frame (extra evidence, never blocks).
  8. Fail-CLOSED       - in active mode an internal error means "try again", never "attendance granted".

SPEED: the face detector is the expensive part (~45 ms/frame on the full frame). After the first frame it is
run only on a crop around the previous face box (~12 ms) with a full-frame re-check every 8th frame, which
also catches a second person walking in. Frames are analysed one at a time and dropped (no 90 images in RAM),
and on success the face encoding of the chosen frame is handed back so the registered-face match does not
have to decode / detect / encode the same picture again.

Site config (site_config.json of THAT site only), mode must be "active" (liveness_service.get_mode):
  jew_hrms_liveness_steps           1-3, default 2     number of random actions
  jew_hrms_liveness_yaw_delta       default 0.10       nose-ratio change needed for a turn
  jew_hrms_liveness_turn_mirror     default false      flip left/right if the camera frames are mirrored
  jew_hrms_liveness_blink_drop      default 0.75       blink = eye-aspect-ratio below this x baseline
  jew_hrms_liveness_bind_tolerance  default 0.50       max face distance between first and last frontal frame
  jew_hrms_liveness_max_failures    default 6          failures before lock-out (0 = never lock)
  jew_hrms_liveness_lockout_seconds default 600
  jew_hrms_liveness_require_blink   default 0          1 = every challenge is ONE head turn + ONE blink (random order)
  jew_hrms_liveness_blink_only      default 0          1 = the challenge is ONE blink only, no head turn (wins over the above)
  jew_hrms_liveness_guided          default 1          1 = the app guides the scan live with MediaPipe Face Landmarker
  jew_hrms_liveness_blink_yaw_tol   default 0.07       a blink counts only on near-frontal frames (turns bend the eye points)
  jew_hrms_liveness_blink_max_frames default 7         eyes closed for at most this many frames in a row (a real blink is short)

GUIDED scan (MediaPipe in the app): the app watches the face live and films each step only when it sees it (blink /
turn), and tags every frame with its step: frames = [{"f": <jpeg base64>, "p": <phase>}], phase 0 = look straight,
1..n = the n steps in order, n+1 = look straight again. The server still decides everything itself from the pictures:
each step is searched only inside its own frames. Plain base64 strings (older app) still work as before.
"""
import base64
import random
import statistics
import time

import frappe

from jew_hrms_mobile import liveness_service as base

STEP_TYPES = ("turn_left", "turn_right", "blink")
TURN_TYPES = ("turn_left", "turn_right")
CHALLENGE_TTL = 60
MIN_FRAMES = 10
MAX_FRAMES = 90
MAX_FRAME_BYTES = 400_000
MAX_SIDE = 480
FULL_CHECK_EVERY = 8

MESSAGES = {
	"liveness_required": "Live face scan is required. Please refresh the app and try again.",
	"liveness_expired": "The live-scan session expired. Please try again.",
	"liveness_error": "The live check could not run. Please try again.",
	"too_few_frames": "Could not keep track of your face. Keep your face inside the frame, in good light, and try again.",
	"face_not_steady": "Could not keep track of your face. Keep your face inside the frame, in good light, and try again.",
	"multiple_faces": "Only one face should be in the frame.",
	"not_facing_camera": "Please look straight at the camera when the scan starts.",
	"eyes_not_visible": "Your eyes are not clearly visible. Face the light, remove cap/glasses if possible, and try again.",
	"no_final_frontal": "Please look straight at the camera again at the end of the scan.",
	"face_changed": "The face changed during the scan. Please try again.",
	"not_live": "This looks like a photo or a screen, not a live face. Please use your real face in good light and try again.",
	"step_failed": "Live check failed. Please follow the on-screen instruction (turn your head slowly / blink) and try again.",
	"blink_not_seen": "Your blink was not seen clearly. Look straight at the camera, blink once normally, and try again.",
	"screen_suspect": "This looks like a video or a screen, not a live face. Hold your own phone in front of your face and try again.",
	"flash_missing": "Please close the app fully, open it again and try again.",
	"blink_timing": "Blink only when the screen says BLINK NOW. Keep your eyes open until then, and try again.",
	"guided_required": "The face check did not load on this phone. Check your internet, close the app fully, open it again and try.",
	# a "blink" in which the whole face squeezed (tilted / shaken photo) - same words as a missed blink on purpose
	"blink_flat": "Your blink was not seen clearly. Look straight at the camera, blink once normally, and try again.",
}

# 10 Dec 2026 - BLINK SIGNAL (no head turn / smile - HR's choice). The app first asks to keep the eyes open for a RANDOM time
# chosen here (jew_hrms_liveness_cue_min_ms .. _max_ms), then shows "BLINK NOW" and accepts only a blink within
# jew_hrms_liveness_cue_window_ms after it. Blinking again and again before the signal, or not blinking after it, fails the
# attempt (counted for the lock-out). A recorded video blinks on its own timing and cannot follow a random signal.
# site_config jew_hrms_liveness_blink_cue = 0 switches it off (the plain blink step as before).
def _cue_settings():
	lo = max(500, _num("jew_hrms_liveness_cue_min_ms", 1000, int))
	hi = max(lo, _num("jew_hrms_liveness_cue_max_ms", 2500, int))
	return lo, hi, max(1000, _num("jew_hrms_liveness_cue_window_ms", 2500, int))


# 10 Dec 2026 - a PRINTED PHOTO held up to the camera passed: the app's guided face check (with the BLINK NOW signal) did not
# start, the app fell back to the plain FILM scan (frames filmed blindly, no signal) and the server took a jolt of the shaken /
# tilted photo for a blink. Two fixes:
#  1. attendance accepts only the guided scan (Rules Center "a.require_guided_scan", per employee - switch it off only for a
#     phone that can never run the guided check). The app no longer falls back; a film scan is refused (not counted as a fail).
#  2. FLAT-PHOTO CHECK in the blink (site_config jew_hrms_liveness_blink_geom_tol, default 0.20, 0 = off): see _vr / _find_blink.
def require_guided(employee):
	if not (_num("jew_hrms_liveness_guided", 1, int) and _num("jew_hrms_liveness_blink_cue", 1, int)):
		return False
	try:
		from jew_hrms_mobile.api import _hr_rule

		return bool(frappe.utils.cint(_hr_rule("a.require_guided_scan", 1, employee)))
	except Exception:
		return True

# 5 Dec 2026 - screen colour check (HR Rules Center "audit.flash_check": Off / Flag only / Block, per employee).
# After the live scan the app lights the screen with 3 colours in a random order chosen here with the one-time
# challenge. A real face in front of the phone picks up that coloured light; a video played on another phone or
# laptop shines its own light and does not follow our random order. The server measures the face colour itself.
FLASH_COLORS = {"r": "#ff0000", "g": "#00ff00", "b": "#0000ff"}


def flash_mode(employee=None):
	try:
		from jew_hrms_mobile import rules
		value = str(rules.live("audit.flash_check", "Off", employee=employee) or "Off")
	except Exception:
		return "Off"
	return value if value in ("Flag only", "Block") else "Off"


def _flash_delta():
	try:
		from jew_hrms_mobile import rules
		return float(rules.live("a.flash_delta", 0.01))
	except Exception:
		return 0.01


def _flash_check(flash_frames, colors):
	"""flash_frames = [{"f": jpeg, "c": colour index}]. For every colour, the face (cheeks / nose, not hair or
	background) must carry MORE of that colour in its own frames than in the other colours' frames, by at least
	a.flash_delta (share of that channel in the face colour). A screen replay does not change with our flash."""
	import face_recognition

	delta = _flash_delta()
	chroma = {}
	for x in flash_frames:
		try:
			i = int(x.get("c"))
		except Exception:
			continue
		if i < 0 or i >= len(colors):
			continue
		rgb = _decode_frame(x.get("f"))
		if rgb is None:
			continue
		locs = face_recognition.face_locations(rgb)
		if len(locs) != 1:
			continue
		t, r, b, l = locs[0]
		h, w = b - t, r - l
		roi = rgb[t + int(0.2 * h): b - int(0.1 * h), l + int(0.15 * w): r - int(0.15 * w)]
		if roi.size == 0:
			continue
		m = roi.reshape(-1, 3).mean(axis=0)
		s = float(m.sum()) + 1e-6
		chroma.setdefault(i, []).append([float(v) / s for v in m])
	avg = {i: [sum(v[k] for v in vs) / len(vs) for k in range(3)] for i, vs in chroma.items()}
	if len(avg) < len(colors):
		return {"ok": False, "why": "no_face", "seen": len(avg), "delta": delta}
	margins = []
	for i, c in enumerate(colors):
		ch = "rgb".index(c)
		margins.append(round(avg[i][ch] - max(avg[j][ch] for j in avg if j != i), 4))
	ok = min(margins) >= delta
	return {"ok": ok, "why": "ok" if ok else "no_colour", "min": min(margins), "margins": margins, "delta": delta,
	        "colors": "".join(colors), "chroma": {str(i): [round(v, 4) for v in avg[i]] for i in sorted(avg)}}


def _num(key, default, cast=float):
	try:
		return cast(frappe.conf.get(key, default))
	except Exception:
		return default


def _challenge_key(token):
	return "jew_liveness_challenge:%s" % token


def _fail_key(employee, scope="att"):
	return "jew_liveness_fail:%s:%s" % (scope, employee)


def _ttl_for(scope):
	# registration: the admin films, then reviews and presses Save - give that a few minutes
	return 300 if scope == "reg" else CHALLENGE_TTL


SMART_TTL = 180


def smart_for(employee):
	"""7 Dec 2026 trial - "smart blink" for the employees listed in site_config jew_hrms_liveness_smart_employees
	(list of Employee ids, or "*" for everyone): the app catches the blink with the person's own eye level, sends the
	frames around the strongest eye-close, does not send a scan with no face / no challenge, retries once by itself,
	and the challenge lives SMART_TTL seconds (slow upload). The server checks below are exactly the same for everyone."""
	try:
		ids = frappe.conf.get("jew_hrms_liveness_smart_employees") or []
		if isinstance(ids, str):
			ids = [x.strip() for x in ids.split(",")]
		return bool(employee) and (employee in ids or "*" in ids)
	except Exception:
		return False


# ---------------------------------------------------------------- lock-out
# scope "att" = the employee's own attendance punches, "reg" = face registration of that employee by an admin
# (separate counters, so enrolment mistakes never lock an employee out of marking attendance).
def lockout_message(employee, scope="att"):
	limit = _num("jew_hrms_liveness_max_failures", 6, int)
	if limit <= 0:
		return None
	try:
		count = int(frappe.cache.get_value(_fail_key(employee, scope)) or 0)
	except Exception:
		return None
	if count >= limit:
		return "Too many failed live-scan attempts. Please wait a few minutes and try again, or contact HR."
	return None


def _record_failure(employee, scope="att"):
	try:
		key = _fail_key(employee, scope)
		count = int(frappe.cache.get_value(key) or 0) + 1
		frappe.cache.set_value(key, count, expires_in_sec=_num("jew_hrms_liveness_lockout_seconds", 600, int))
	except Exception:
		pass


def _clear_failures(employee, scope="att"):
	try:
		frappe.cache.delete_value(_fail_key(employee, scope))
	except Exception:
		pass


def failure_count(employee, scope="att"):
	"""Failed live scans in a row (each failure keeps the counter for jew_hrms_liveness_lockout_seconds). 11 Dec 2026: the lock-out
	is off (site_config jew_hrms_liveness_max_failures = 0, unlimited retries) - this count only drives the Dept Head / HR alert."""
	try:
		return int(frappe.cache.get_value(_fail_key(employee, scope)) or 0)
	except Exception:
		return 0


# ---------------------------------------------------------------- challenge
def new_challenge(employee, scope="att"):
	count = max(1, min(3, _num("jew_hrms_liveness_steps", 2, int)))
	rng = random.SystemRandom()
	if _num("jew_hrms_liveness_blink_only", 0, int):
		# blink only, no head turn (HR's choice). A still photo cannot pass the strict blink rule below (both eyes, short,
		# open -> closed -> open on a frontal face) and the MiniFASNet photo / screen score still runs on the chosen frame.
		steps = ["blink"]
	elif _num("jew_hrms_liveness_require_blink", 0, int):
		# one blink + one head turn (a lone blink can be faked by a video of the person blinking), random order / side;
		# a third step (steps = 3) is the other side's turn
		turns = list(TURN_TYPES)
		rng.shuffle(turns)
		steps = ["blink", turns[0]] + ([turns[1]] if count >= 3 else [])
		rng.shuffle(steps)
	else:
		steps = rng.sample(STEP_TYPES, count)
		if not any(s in TURN_TYPES for s in steps):
			# a lone blink could in theory be faked by landmark noise on a still picture - always include a turn
			steps[rng.randrange(len(steps))] = rng.choice(TURN_TYPES)
	colors = None
	if scope == "att" and flash_mode(employee) != "Off":
		colors = ["r", "g", "b"]
		rng.shuffle(colors)
	token = frappe.generate_hash(length=32)
	smart = scope == "att" and smart_for(employee)
	ttl = max(_ttl_for(scope), SMART_TTL) if smart else _ttl_for(scope)
	frappe.cache.set_value(
		_challenge_key(token), {"employee": employee, "steps": steps, "at": time.time(), "scope": scope, "colors": colors, "ttl": ttl}, expires_in_sec=ttl
	)
	out = {"token": token, "steps": steps, "ttl": ttl, "guided": bool(_num("jew_hrms_liveness_guided", 1, int)),
	       "flash": [FLASH_COLORS[c] for c in colors] if colors else None, "smart": smart}
	if scope == "att" and _num("jew_hrms_liveness_blink_cue", 1, int):
		# random wait before every blink step's "BLINK NOW" signal (see _cue_settings)
		lo, hi, window = _cue_settings()
		out["blink_cues"] = [rng.randint(lo, hi) for s in steps if s == "blink"]
		out["blink_window_ms"] = window
	if scope == "att" and require_guided(employee):
		out["guided_required"] = True   # the app must not fall back to the plain film scan
	return out


def _consume(token, employee, scope="att"):
	data = _consume_data(token, employee, scope)
	return list(data.get("steps") or []) if data else None


def _consume_data(token, employee, scope="att"):
	"""Single use: the token is deleted the moment it is read, whatever the outcome of the attempt.
	A token issued for one scope (attendance / registration) is useless in the other."""
	if not token:
		return None
	key = _challenge_key(str(token))
	data = frappe.cache.get_value(key)
	if not data:
		return None
	frappe.cache.delete_value(key)
	if data.get("employee") != employee or (data.get("scope") or "att") != scope:
		return None
	if time.time() - float(data.get("at") or 0) > float(data.get("ttl") or _ttl_for(scope)) + 5:
		return None
	return data


# ---------------------------------------------------------------- frame analysis
def _decode_frame(b64):
	import cv2
	import numpy as np

	text = str(b64)
	if text.startswith("data:") and "," in text:
		text = text.split(",", 1)[1]
	raw = base64.b64decode(text)
	if not raw or len(raw) > MAX_FRAME_BYTES:
		return None
	bgr = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
	if bgr is None:
		return None
	longest = max(bgr.shape[:2])
	if longest > MAX_SIDE:
		scale = MAX_SIDE / float(longest)
		bgr = cv2.resize(bgr, (int(bgr.shape[1] * scale), int(bgr.shape[0] * scale)), interpolation=cv2.INTER_AREA)
	return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def _dist(a, b):
	return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _locate(rgb, prev_nbox, force_full):
	"""Face boxes in this frame. After the first frame, look only in a crop around where the face just was
	(3-4x cheaper); fall back to the whole frame whenever the crop does not give exactly one face."""
	import face_recognition
	import numpy as np

	if prev_nbox is not None and not force_full:
		height, width = rgb.shape[:2]
		t, r, b, l = prev_nbox
		top, bottom, left, right = t * height, b * height, l * width, r * width
		margin = 0.6 * max(right - left, bottom - top)
		y1, y2 = int(max(0, top - margin)), int(min(height, bottom + margin))
		x1, x2 = int(max(0, left - margin)), int(min(width, right + margin))
		if y2 - y1 >= 80 and x2 - x1 >= 80:
			found = face_recognition.face_locations(np.ascontiguousarray(rgb[y1:y2, x1:x2]))
			if len(found) == 1:
				ft, fr, fb, fl = found[0]
				return [(ft + y1, fr + x1, fb + y1, fl + x1)], False
	return face_recognition.face_locations(rgb), True


def _vr(lm):
	"""Face shape for the flat-photo check: how far the nose bottom sits below the line through the eye corners, divided by the
	distance between the eyes. A real blink moves only the eyelids - eye corners and nose stay where they are, so this hardly
	changes. A flat photo tilted / shaken to fake a blink squeezes the WHOLE face, so this drops together with the eyes."""
	try:
		le, ri, nose = lm["left_eye"], lm["right_eye"], lm["nose_tip"]
		cl = ((le[0][0] + le[3][0]) / 2.0, (le[0][1] + le[3][1]) / 2.0)
		cr = ((ri[0][0] + ri[3][0]) / 2.0, (ri[0][1] + ri[3][1]) / 2.0)
		nx = sum(p[0] for p in nose) / float(len(nose))
		ny = sum(p[1] for p in nose) / float(len(nose))
		dx, dy = cr[0] - cl[0], cr[1] - cl[1]
		iod = _dist(cl, cr)
		if iod < 4:
			return None
		return abs(dx * (ny - cl[1]) - dy * (nx - cl[0])) / (iod * iod)
	except Exception:
		return None


def _frame_metrics(rgb, prev_nbox=None, force_full=True):
	"""{faces, yaw, ear, size, box, nbox} - yaw = nose position between the jaw edges (0.5 = straight on)."""
	import face_recognition

	locations, full = _locate(rgb, prev_nbox, force_full)
	if len(locations) != 1:
		return {"faces": len(locations), "full": full}
	landmarks = face_recognition.face_landmarks(rgb, locations)
	if not landmarks:
		return {"faces": 1}
	lm = landmarks[0]
	chin, nose = lm["chin"], lm["nose_tip"]
	jaw_left, jaw_right = chin[0][0], chin[-1][0]
	width = float(jaw_right - jaw_left)
	if width <= 4:
		return {"faces": 1}
	nose_x = sum(p[0] for p in nose) / float(len(nose))

	def ear(eye):
		return (_dist(eye[1], eye[5]) + _dist(eye[2], eye[4])) / (2.0 * _dist(eye[0], eye[3]) + 1e-6)

	top, right, bottom, left = locations[0]
	height_px, width_px = rgb.shape[:2]
	ear_l, ear_r = ear(lm["left_eye"]), ear(lm["right_eye"])
	return {
		"faces": 1,
		"yaw": (nose_x - jaw_left) / width,
		"ear": (ear_l + ear_r) / 2.0,
		"ear_l": ear_l,
		"ear_r": ear_r,
		"vr": _vr(lm),
		"size": (right - left) / float(width_px),
		"box": locations[0],
		"full": full,
		"nbox": (top / float(height_px), right / float(width_px), bottom / float(height_px), left / float(width_px)),
	}


def _find_blink(cands, ear_b, ear_bl, ear_br, yaw_b, drop, recover, yaw_tol, max_closed, start_open=False, after=None, eye_margin=0.05,
                geom_tol=0.0, vr_b=None, geom_log=None):
	"""cands = [(index, metrics)] in time order. A blink = on NEAR-FRONTAL frames only (a head turn bends the eye points and
	looks like a blink), the eyes are open, then BOTH eyes close (each below its own open-eye level), for at most
	`max_closed` frames in a row (a real blink is short - a photo with eyes shut or a long squint is not), then open again
	within the next 3 frames. Returns the index of the first closed frame, or None.
	start_open (guided app): the frames just BEFORE this step (phase 0, filmed only with open eyes) count as the open eyes
	before the blink - the phone keeps a short ring of frames, so a blink right at its start had no open frame in front.
	after (guided app): the frames of the NEXT phase ("look straight again"). The phone stops the blink step as soon as it
	sees the eyes open again, so the re-opened eyes are often only in those next frames - they count for "open again".
	eye_margin: each eye must be below (drop + eye_margin) x its own open level (the average of both eyes below drop).
	geom_tol (flat-photo check, 10 Dec 2026): at the most-closed frame the face shape (_vr) may differ from the open eyes just
	before it (else the scan's open-eye level vr_b) by at most geom_tol (squeezed) / 1.5 x geom_tol (stretched); otherwise the
	"blink" was the whole face moving - a tilted or shaken photo - and it is not counted. Each checked candidate's change goes
	into geom_log (None = no face-shape data: the candidate is judged as before)."""
	front = [(i, m) for i, m in cands if abs(m["yaw"] - yaw_b) <= yaw_tol]
	tail = [m for i, m in (after or []) if abs(m["yaw"] - yaw_b) <= yaw_tol]

	def closed(m):
		return (m["ear"] < drop * ear_b and m.get("ear_l", m["ear"]) < (drop + eye_margin) * ear_bl
		        and m.get("ear_r", m["ear"]) < (drop + eye_margin) * ear_br)

	def opened(m):
		return m["ear"] >= recover * ear_b

	k, seen_open, n = 0, bool(start_open), len(front)
	while k < n:
		i, m = front[k]
		if opened(m):
			seen_open = True
			k += 1
			continue
		if closed(m):
			run = 1
			while k + run < n and closed(front[k + run][1]):
				run += 1
			nxt = [front[j][1] for j in range(k + run, min(n, k + run + 3))]
			if len(nxt) < 3:
				nxt += tail[:3 - len(nxt)]
			if seen_open and run <= max_closed and any(opened(x) for x in nxt):
				if not geom_tol:
					return i
				ref = [m2["vr"] for _, m2 in front[max(0, k - 6):k] if opened(m2) and m2.get("vr")][-3:]
				r = statistics.median(ref) if ref else vr_b
				deep = min((front[j][1] for j in range(k, k + run)), key=lambda x: x["ear"])
				dev = (deep["vr"] / r - 1.0) if (r and deep.get("vr")) else None
				if geom_log is not None:
					geom_log.append(None if dev is None else round(dev, 3))
				if dev is None or -geom_tol <= dev <= geom_tol * 1.5:
					return i
				# the whole face squeezed / stretched with the "blink": a tilted or shaken photo - look for a real blink
			seen_open = False   # a long closed stretch needs fresh open eyes before the next try
			k += run
			continue
		k += 1
	return None


def evaluate_steps(metrics, steps, yaw_delta=0.10, mirror=False, blink_drop=0.75, blink_recover=0.88, hold=1, min_valid_ratio=0.0,
                   phases=None, blink_yaw_tol=0.07, blink_max_frames=7, blink_eye_margin=0.05, blink_geom_tol=0.0):
	"""Pure function (unit-testable): did this per-frame metric series perform `steps` in order?
	phases (guided app): one phase number per frame - 0 = look straight, 1..n = step n, n+1 = look straight again; each step
	is then searched only in its own frames. Without phases every step is searched in the frames after the previous one.
	Returns (ok, reason, info). info carries the indices the caller needs for frame selection."""
	if len(metrics) < MIN_FRAMES:
		return False, "too_few_frames", {}
	if phases is not None and len(phases) != len(metrics):
		phases = None
	valid = [(i, m) for i, m in enumerate(metrics) if m and m.get("faces") == 1 and "yaw" in m]
	if sum(1 for m in metrics if m and m.get("faces", 0) > 1) >= 2:
		return False, "multiple_faces", {}
	if len(valid) < max(MIN_FRAMES * 0.8, max(0.6, min_valid_ratio) * len(metrics)):
		return False, "face_not_steady", {}
	baseline = ([(i, m) for i, m in valid if phases[i] == 0][-6:] if phases else []) or valid[:4]
	yaw_b = statistics.median(m["yaw"] for _, m in baseline)
	if abs(yaw_b - 0.5) > 0.16:
		return False, "not_facing_camera", {}
	# Eye baseline = the typical OPEN-eye value over the whole scan (frames where the head is near straight).
	# The first few frames are noisy while the person settles in, and a blink is only a handful of outliers,
	# so the median of the whole series is far steadier than the first four frames.
	straight_m = [m for _, m in valid if abs(m["yaw"] - yaw_b) <= 0.08] or [m for _, m in baseline]
	ear_b = statistics.median(m["ear"] for m in straight_m)
	ear_bl = statistics.median(m.get("ear_l", m["ear"]) for m in straight_m)
	ear_br = statistics.median(m.get("ear_r", m["ear"]) for m in straight_m)
	if ear_b < 0.12:
		return False, "eyes_not_visible", {}
	pos = baseline[-1][0]
	blink_phase, blink_low = None, None
	vrs = [m["vr"] for m in straight_m if m.get("vr") and m["ear"] >= blink_recover * ear_b]
	vr_b = statistics.median(vrs) if vrs else None
	geom = []
	for k, step in enumerate(steps, 1):
		later = [(i, m) for i, m in valid if phases[i] == k] if phases else [(i, m) for i, m in valid if i > pos]
		if step == "blink":
			after = [(i, m) for i, m in valid if phases[i] == k + 1] if phases else None
			low = _find_blink(later, ear_b, ear_bl, ear_br, yaw_b, blink_drop, blink_recover, blink_yaw_tol, max(1, int(blink_max_frames)),
			                  start_open=bool(phases) and k == 1, after=after, eye_margin=blink_eye_margin,
			                  geom_tol=blink_geom_tol, vr_b=vr_b, geom_log=geom)
			if low is None:
				# every eye-close found moved the whole face with it: a tilted / shaken photo
				flat = any(g is not None and not (-blink_geom_tol <= g <= blink_geom_tol * 1.5) for g in geom)
				return False, ("blink_flat" if flat else "blink_not_seen"), {"step": step, "geom": geom}
			pos = max(pos, low)
			blink_phase, blink_low = k, low
			continue
		if step in ("turn_left", "turn_right"):
			# raw (un-mirrored) frame: the user's LEFT is the image's right, so a left turn raises the ratio
			want = 1.0 if step == "turn_left" else -1.0
			if mirror:
				want = -want
			vmap = dict(valid)

			def _turned(j):
				mj = vmap.get(j)
				return mj is not None and (mj["yaw"] - yaw_b) * want >= yaw_delta

			hit = next((i for i, m in later if _turned(i) and all(_turned(i + d) for d in range(1, max(1, int(hold))))), None)
			if hit is None:
				return False, "step_failed", {"step": step}
			pos = hit
		else:
			return False, "step_failed", {"step": step}
	# the person must be facing the camera again at the end (needed for the face-swap check): in the last
	# quarter of the scan, after the final step, and clearly NOT still turned (a turned head is 0.10+ away)
	back_tol = max(0.05, yaw_delta * 0.6)

	def _frontal_again(m):
		return (abs(m["yaw"] - 0.5) <= 0.10 or abs(m["yaw"] - yaw_b) <= back_tol) and abs(m["yaw"] - yaw_b) < yaw_delta

	if phases:
		finals = [(i, m) for i, m in valid if phases[i] == len(steps) + 1 and _frontal_again(m)]
		if not finals and blink_phase == len(steps):
			# the last step was a blink: a blink is only accepted on near-frontal frames, so the open-eyed frontal frames
			# right AFTER it (same phase) are an equally good late frame for the face-swap check below
			finals = [(i, m) for i, m in valid if i > blink_low and phases[i] == blink_phase and _frontal_again(m)
			          and abs(m["yaw"] - yaw_b) <= blink_yaw_tol and m["ear"] >= blink_recover * ear_b]
	else:
		tail_from = len(metrics) - max(4, int(len(metrics) * 0.25))
		finals = [(i, m) for i, m in valid if i >= max(tail_from, pos) and _frontal_again(m)]
	if not finals:
		return False, "no_final_frontal", {}
	first_idx = min(baseline, key=lambda im: abs(im[1]["yaw"] - 0.5))[0]
	last_idx = min(finals, key=lambda im: abs(im[1]["yaw"] - 0.5))[0]
	return True, "ok", {"first_idx": first_idx, "last_idx": last_idx, "yaw_b": yaw_b, "ear_b": ear_b, "geom": geom}


def _encoding(rgb, box):
	import face_recognition

	encodings = face_recognition.face_encodings(rgb, known_face_locations=[box])
	return encodings[0] if encodings else None


def _trace(metrics, key):
	return "[" + ",".join("-" if not m or m.get(key) is None else ("%.2f" % m[key]) for m in metrics) + "]"


def _result(ok, code, message=None, **extra):
	out = {"code": code, "message": message or MESSAGES.get(code, MESSAGES["liveness_error"])}
	out.update(extra)
	return ok, out


def verify_active(employee, token, frames_json, scope="att"):
	"""-> (ok, result). On success result["frame"] is the server-chosen frontal frame (base64 JPEG) and
	result["encoding"] its face encoding (list) - the caller uses them for the registered-face MATCH (scope
	"att") or the face to ENROL (scope "reg"). On failure result has code + user message."""
	started = time.perf_counter()
	site = getattr(frappe.local, "site", "?")
	locked = lockout_message(employee, scope)
	if locked:
		return _result(False, "liveness_locked", locked)
	if not token or not frames_json:
		return _result(False, "liveness_required")
	cdata = _consume_data(token, employee, scope) or {}
	steps = list(cdata.get("steps") or [])
	colors = cdata.get("colors")
	if not steps:
		_record_failure(employee, scope)
		return _result(False, "liveness_expired")
	try:
		frames = frappe.parse_json(frames_json) if isinstance(frames_json, str) else frames_json
		# screen colour check frames ({"f", "c"}) travel with the scan frames - take them out first
		flash_frames = []
		if isinstance(frames, list):
			flash_frames = [x for x in frames if isinstance(x, dict) and "c" in x][:12]
			frames = [x for x in frames if not (isinstance(x, dict) and "c" in x)]
			# blink signal (10 Dec 2026): the app reports a blink before the signal (again and again) or none after it
			cue_fail = next((str(x.get("cue")) for x in frames if isinstance(x, dict) and x.get("cue")), None)
			frames = [x for x in frames if not (isinstance(x, dict) and "cue" in x)]
			if cue_fail:
				_record_failure(employee, scope)
				base._log().info("site=%s emp=%s ACTIVE scope=%s steps=%s ok=False reason=blink_timing cue=%s frames=%s", site, employee, scope, steps, cue_fail, len(frames))
				return _result(False, "liveness_failed", MESSAGES["blink_timing"], reason="blink_timing")
		if not isinstance(frames, list) or len(frames) < MIN_FRAMES or len(frames) > MAX_FRAMES:
			_record_failure(employee, scope)
			base._log().info("site=%s emp=%s ACTIVE scope=%s steps=%s FAIL=bad_frame_count n=%s", site, employee, scope, steps, len(frames) if isinstance(frames, list) else "?")
			return _result(False, "too_few_frames")
		# guided app: [{"f": jpeg, "p": phase}] - older app: plain jpeg strings
		phases = None
		if all(isinstance(x, dict) for x in frames):
			try:
				phases = [int(x.get("p")) for x in frames]
				if any(p < 0 or p > len(steps) + 1 for p in phases):
					phases = None
			except Exception:
				phases = None
			frames = [x.get("f") for x in frames]
		if scope == "att" and phases is None and require_guided(employee):
			# 10 Dec 2026: the plain film scan (no BLINK NOW signal) is how a printed photo got through - refused, not counted
			base._log().info("site=%s emp=%s ACTIVE scope=%s steps=%s ok=False reason=guided_required frames=%s guided=False", site, employee, scope, steps, len(frames))
			return _result(False, "liveness_failed", MESSAGES["guided_required"], reason="guided_required")
		# one frame at a time - only the metrics are kept, never the decoded pictures
		metrics, previous = [], None
		for n, frame in enumerate(frames):
			rgb = _decode_frame(frame)
			if rgb is None:
				metrics.append(None)
				previous = None
				continue
			m = _frame_metrics(rgb, previous, force_full=(n % FULL_CHECK_EVERY == 0))
			metrics.append(m)
			previous = m.get("nbox") if m.get("faces") == 1 else None
		t_frames = (time.perf_counter() - started) * 1000.0
		ok, reason, info = evaluate_steps(
			metrics, steps,
			yaw_delta=_num("jew_hrms_liveness_yaw_delta", 0.10),
			mirror=bool(frappe.conf.get("jew_hrms_liveness_turn_mirror")),
			blink_drop=_num("jew_hrms_liveness_blink_drop", 0.75),
			# 5 Dec 2026: re-open level 0.85 (was 0.88), head tolerance 0.10 (was 0.07), each eye < drop + 0.10 (was + 0.05) -
			# replay of 719 logged scans: more real blinks pass, the "eyes closed below drop" rule itself is unchanged
			blink_recover=_num("jew_hrms_liveness_blink_recover", 0.85),
			hold=_num("jew_hrms_liveness_turn_hold", 1, int),
			min_valid_ratio=_num("jew_hrms_liveness_min_valid_ratio", 0.0),
			phases=phases,
			blink_yaw_tol=_num("jew_hrms_liveness_blink_yaw_tol", 0.10),
			blink_max_frames=_num("jew_hrms_liveness_blink_max_frames", 7, int),
			blink_eye_margin=_num("jew_hrms_liveness_blink_eye_margin", 0.10),
			# 10 Dec 2026 flat-photo check (0 = off)
			blink_geom_tol=_num("jew_hrms_liveness_blink_geom_tol", 0.20),
		)
		enc_first, passive = None, None
		full_checks = sum(1 for m in metrics if m and m.get("full"))
		if ok:
			import numpy as np

			first_rgb = _decode_frame(frames[info["first_idx"]])
			last_rgb = _decode_frame(frames[info["last_idx"]])
			enc_first = _encoding(first_rgb, metrics[info["first_idx"]]["box"])
			enc_last = _encoding(last_rgb, metrics[info["last_idx"]]["box"])
			if enc_first is None or enc_last is None:
				ok, reason = False, "face_not_steady"
			else:
				info["bind_dist"] = float(np.linalg.norm(enc_first - enc_last))
				if info["bind_dist"] > _num("jew_hrms_liveness_bind_tolerance", 0.50):
					ok, reason = False, "face_changed"
			if ok and _num("jew_hrms_liveness_passive", 1, int):
				# extra evidence only (never blocks in active mode): the single-image MiniFASNet score.
				# Set site_config jew_hrms_liveness_passive = 0 to skip it (saves ~0.4 s per scan); default keeps it.
				passive = base.evaluate(first_rgb, metrics[info["first_idx"]]["box"], employee, force=True)
				pmin = frappe.conf.get("jew_hrms_liveness_passive_min")
				if pmin is not None and passive and passive.get("score") is not None and passive["score"] < float(pmin):
					ok, reason = False, "not_live"
		flash = None
		if ok and colors:
			mode = flash_mode(employee)
			try:
				flash = _flash_check(flash_frames, colors) if flash_frames else {"ok": False, "why": "missing"}
			except Exception:
				base._log().error("site=%s emp=%s FLASH check crashed", site, employee, exc_info=True)
				flash = {"ok": False, "why": "error"}
			flash["mode"] = mode
			base._log().info("site=%s emp=%s FLASH %s", site, employee, frappe.as_json(flash, indent=None))
			if mode == "Block" and not flash["ok"]:
				ok, reason = False, ("flash_missing" if flash.get("why") == "missing" else "screen_suspect")
		base._log().info(
			"site=%s emp=%s ACTIVE scope=%s steps=%s ok=%s reason=%s frames=%s valid=%s bind=%s passive=%s ms=%.0f t_frames=%.0f t_enc_passive=%.0f full_detects=%s guided=%s phases=%s yaw=%s ear=%s ear_l=%s ear_r=%s vr=%s geom=%s",
			site, employee, scope, steps, ok, reason, len(metrics), sum(1 for m in metrics if m and "yaw" in m),
			("%.3f" % info["bind_dist"]) if "bind_dist" in info else "-", (passive or {}).get("score", "-"),
			(time.perf_counter() - started) * 1000.0, t_frames, (time.perf_counter() - started) * 1000.0 - t_frames,
			full_checks, bool(phases), "".join(str(p) for p in phases) if phases else "-",
			_trace(metrics, "yaw"), _trace(metrics, "ear"), _trace(metrics, "ear_l"), _trace(metrics, "ear_r"),
			_trace(metrics, "vr"), (info or {}).get("geom"),
		)
		if not ok:
			_record_failure(employee, scope)
			return _result(False, "liveness_failed", MESSAGES.get(reason, MESSAGES["step_failed"]), reason=reason)
		_clear_failures(employee, scope)
		return _result(True, "success", "Live scan passed.", frame=frames[info["first_idx"]], encoding=[float(v) for v in enc_first], flash=flash, passive=passive)
	except Exception:
		base._log().error("site=%s emp=%s ACTIVE liveness analysis crashed (fail-closed)", site, employee, exc_info=True)
		return _result(False, "liveness_error")
