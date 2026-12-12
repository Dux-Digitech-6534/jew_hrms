"""Strict face identity with OpenCV YuNet (face detector) + SFace (face recognizer) - 10 Dec 2026.

Why: the dlib model (face_recognition) mixes up look-alikes - on 10 Dec Vinayak Badodiya marked Vishnu Dangi's IN with his own
face (dlib: 0.57 to Vishnu, limit 0.60). On 1,855 real punch photos SFace refused 0.7% of genuine punches (dlib 2.2%), and the
STRICT rule "the best match among ALL registered faces must be the logged-in employee" refused 1.2% (dlib 6.1%), while both
proxy cases (Vinayak/Vishnu, Rajkumar/Narendra) were caught clearly.

Models (NOT in git, ~38 MB): site_config "jew_hrms_sface_dir" (default /home/frappe/face_models) must hold
  face_detection_yunet_2023mar.onnx  (OpenCV Zoo, MIT)    sha256 8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
  face_recognition_sface_2021dec.onnx (OpenCV Zoo, Apache-2.0) sha256 0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
Without them everything here returns None and the punch falls back to the dlib check.

Registered faces: the SFace feature of every active JEW Employee Face is computed from its saved photo the first time it is
needed and kept in the field "sface_feature" (JSON, 128 floats). Matching = cosine similarity (higher = more alike).
"""
import json
import os
import threading

import frappe

YUNET = "face_detection_yunet_2023mar.onnx"
SFACE = "face_recognition_sface_2021dec.onnx"
SFACE_MIN = 0.363          # OpenCV's own SFace cosine match limit (Rules Center "a.sface_min")
SFACE_DUP = 0.60           # two REGISTERED faces this alike = the same person on two employee records (Vijay 0.86, Ramesh 0.67)
_lock = threading.Lock()
_models = {"det": None, "rec": None, "tried": False}
_matrix = {"sig": None, "ids": [], "m": None}


def _dir():
	return frappe.conf.get("jew_hrms_sface_dir") or "/home/frappe/face_models"


def _load():
	"""(detector, recognizer) or (None, None) when the models / OpenCV are not available. Loaded once per worker."""
	if _models["det"] is not None:
		return _models["det"], _models["rec"]
	with _lock:
		if _models["det"] is None and not _models["tried"]:
			_models["tried"] = True
			try:
				import cv2
				d, r = os.path.join(_dir(), YUNET), os.path.join(_dir(), SFACE)
				if os.path.exists(d) and os.path.exists(r):
					_models["det"] = cv2.FaceDetectorYN.create(d, "", (320, 320), 0.8, 0.3, 5000)
					_models["rec"] = cv2.FaceRecognizerSF.create(r, "")
			except Exception:
				frappe.log_error(frappe.get_traceback(), "JEW HRMS SFace models could not be loaded")
	return _models["det"], _models["rec"]


def available():
	return _load()[0] is not None


def _decode(image):
	"""base64 / data-URL JPEG or raw bytes -> BGR image, else None."""
	try:
		import base64
		import cv2
		import numpy as np
		data = image
		if isinstance(image, str):
			text = image.split(",", 1)[1] if "," in image[:100] else image
			data = base64.b64decode(text)
		return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
	except Exception:
		return None


def feature(image):
	"""Unit-length SFace feature (numpy, 128) of the largest face in the picture, else None."""
	det, rec = _load()
	if det is None:
		return None
	img = _decode(image)
	if img is None:
		return None
	try:
		import numpy as np
		h, w = img.shape[:2]
		det.setInputSize((w, h))
		_, faces = det.detect(img)
		if faces is None or len(faces) == 0:
			return None
		f = max(faces, key=lambda x: x[2] * x[3])
		v = rec.feature(rec.alignCrop(img, f)).flatten().astype("float64")
		n = float(np.linalg.norm(v))
		return v / n if n > 0 else None
	except Exception:
		frappe.log_error(frappe.get_traceback(), "JEW HRMS SFace feature failed")
		return None


def ensure_field():
	"""One-time / idempotent: the field that keeps each registered face's SFace feature."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
	create_custom_fields({"JEW Employee Face": [{"fieldname": "sface_feature", "label": "SFace feature", "fieldtype": "Long Text",
	                                              "read_only": 1, "hidden": 1, "no_copy": 1, "insert_after": "face_template"}]}, update=True)


def _ready():
	try:
		return frappe.db.has_column("JEW Employee Face", "sface_feature")
	except Exception:
		return False


def _file_bytes(url):
	try:
		c = frappe.get_doc("File", {"file_url": url}).get_content()
		return c.encode("latin-1", "ignore") if isinstance(c, str) else c
	except Exception:
		return None


def registered_matrix():
	"""(employee ids, N x 128 matrix) of the active registered faces of active employees, computing and saving any missing
	feature from the saved face photo. Rebuilt only when faces change."""
	import numpy as np
	if not _ready() or not available():
		return [], None
	q = """from `tabJEW Employee Face` f join `tabEmployee` e on e.name = f.employee where f.is_active = 1 and e.status = 'Active'"""
	sig = frappe.db.sql("select count(*), max(f.modified), sum(ifnull(f.sface_feature, '') = '') " + q)[0]
	sig = (sig[0], str(sig[1]))
	if _matrix["sig"] == sig and _matrix["m"] is not None:
		return _matrix["ids"], _matrix["m"]
	ids, vecs = [], []
	for r in frappe.db.sql("select f.name, f.employee, f.face_image, f.sface_feature " + q, as_dict=True):
		v = None
		if r.sface_feature:
			try:
				v = np.array(json.loads(r.sface_feature), dtype="float64")
			except Exception:
				v = None
		if v is None and r.face_image:
			b = _file_bytes(r.face_image)
			v = feature(b) if b else None
			if v is not None:
				frappe.db.set_value("JEW Employee Face", r.name, "sface_feature", json.dumps([round(float(x), 6) for x in v]), update_modified=False)
		if v is not None and v.shape == (128,):
			ids.append(r.employee)
			vecs.append(v)
	_matrix.update({"sig": sig, "ids": ids, "m": np.stack(vecs) if vecs else None})
	return ids, _matrix["m"]


# 12 Dec 2026: "someone else's face" only with a CLEAR lead. A dark late-night scan matched its own employee 0.41 and a
# colleague 160 km away 0.47 and was refused + mailed. Real proxy tries seen so far: other 0.59-0.83, own 0.02-0.31.
# Rules Center a.sface_other_min / a.sface_other_margin.
SFACE_OTHER_MIN = 0.50
SFACE_OTHER_MARGIN = 0.10


def identify(employee, image, min_sim=SFACE_MIN, other_min=SFACE_OTHER_MIN, margin=SFACE_OTHER_MARGIN):
	"""Strict identity of the punch face. None = SFace cannot decide (no models / no registered SFace feature for this
	employee / no face found) -> the caller keeps the dlib result. Otherwise a dict:
	  own        similarity with this employee's registered face
	  other      the most similar OTHER employee and his similarity (other_sim)
	  ok         own >= min_sim and nobody else is CLEARLY more similar
	  reason     "ok" / "not_matched" / "other_employee" (other_sim >= other_min AND other_sim - own >= margin)."""
	ids, m = registered_matrix()
	if m is None or employee not in ids:
		return None
	v = feature(image)
	if v is None:
		return None
	sims = m @ v
	mine = [i for i in range(len(ids)) if ids[i] == employee]
	own = max(float(sims[i]) for i in mine)
	# the SAME person registered on another employee record too (duplicate record, e.g. HR-EMP-00411 / HR-EMP-00032): that
	# record's face is as alike as the employee's own registered face -> not "someone else" (HR should close the duplicate)
	same = m[mine] @ m.T
	other, other_sim = None, -1.0
	for i in range(len(ids)):
		if ids[i] != employee and float(same[:, i].max()) < SFACE_DUP and float(sims[i]) > other_sim:
			other, other_sim = ids[i], float(sims[i])
	if other is not None and other_sim >= max(min_sim, other_min) and other_sim - own >= margin:
		reason = "other_employee"
	elif own < min_sim:
		reason = "not_matched"
	else:
		reason = "ok"
	return {"own": round(own, 4), "other": other, "other_sim": round(other_sim, 4), "min": min_sim, "ok": reason == "ok", "reason": reason}
