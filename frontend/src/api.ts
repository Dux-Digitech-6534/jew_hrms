export const API = {
  login: "jew_hrms_mobile.api.login",
  getSessionUser: "jew_hrms_mobile.api.get_session_user",
  capabilities: "jew_hrms_mobile.api.capabilities",
  getEmployeeProfile: "jew_hrms_mobile.api.get_employee_profile",
  getDashboard: "jew_hrms_mobile.api.get_dashboard",
  getTodayAttendanceStatus: "jew_hrms_mobile.api.get_today_attendance_status",
  checkMyGeofence: "jew_hrms_mobile.api.check_my_geofence",
  myLastPunchPlace: "jew_hrms_mobile.api.my_last_punch_place",
  markAttendance: "jew_hrms_mobile.api.mark_attendance",
  livenessStart: "jew_hrms_mobile.api.liveness_start",
  getAttendanceHistory: "jew_hrms_mobile.api.get_attendance_history",
  getAttendanceCalendar: "jew_hrms_mobile.api.get_attendance_calendar",
  changeEmployeeAttendance: "jew_hrms_mobile.api.change_employee_attendance",
  markEmployeeAbsentTwoDays: "jew_hrms_mobile.api.mark_employee_absent_two_days",
  getFaceStatus: "jew_hrms_mobile.api.get_face_status",
  registerEmployeeFace: "jew_hrms_mobile.api.register_employee_face",
  registerMyFace: "jew_hrms_mobile.face_approval.register_my_face",
  getPendingFaceApprovals: "jew_hrms_mobile.face_approval.get_pending_face_approvals",
  decideFaceApproval: "jew_hrms_mobile.face_approval.decide_face_approval",
  updateEmployeeFace: "jew_hrms_mobile.api.update_employee_face",
  getLocations: "jew_hrms_mobile.api.get_locations",
  getStaffLocations: "jew_hrms_mobile.api.get_staff_locations",
  addRegularizationReason: "jew_hrms_mobile.api.add_regularization_reason",
  getStaffRequests: "jew_hrms_mobile.api.get_staff_requests",
  getMyDecisions:"jew_hrms_mobile.api.get_my_decisions",
  getTeamLeaves: "jew_hrms_mobile.api.get_team_leaves",
  hodCancelLeave: "jew_hrms_mobile.api.hod_cancel_leave",
  saveLocation: "jew_hrms_mobile.api.save_location",
  deleteLocation: "jew_hrms_mobile.api.delete_location",
  assignEmployeeLocation: "jew_hrms_mobile.api.assign_employee_location",
  removeEmployeeLocation: "jew_hrms_mobile.api.remove_employee_location",
  setEmployeeLocationRadius: "jew_hrms_mobile.api.set_employee_location_radius",
  getEmployeeLocations: "jew_hrms_mobile.api.get_employee_locations",
  getLeaveDashboard: "jew_hrms_mobile.api.get_leave_dashboard",
  getLeaveTypes: "jew_hrms_mobile.api.get_leave_types",
  applyLeave: "jew_hrms_mobile.api.apply_leave",
  getLeaveWhatsapp: "jew_hrms_mobile.api.get_leave_whatsapp",
  getRequestWhatsapp: "jew_hrms_mobile.api.get_request_whatsapp",
  getMyLeaves: "jew_hrms_mobile.api.get_my_leaves",
  cancelLeave: "jew_hrms_mobile.api.cancel_leave",
  updateLeave: "jew_hrms_mobile.api.update_leave",
  getPendingLeaves: "jew_hrms_mobile.api.get_pending_leaves",
  getOnLeaveToday: "jew_hrms_mobile.api.get_on_leave_today",
  approveLeave: "jew_hrms_mobile.api.approve_leave",
  rejectLeave: "jew_hrms_mobile.api.reject_leave",
  getNotifications: "jew_hrms_mobile.api.get_notifications",
  getEmployeeList: "jew_hrms_mobile.api.get_employee_list",
  getApproversOverview: "jew_hrms_mobile.api.get_approvers_overview",
  getLeavePolicy: "jew_hrms_mobile.api.get_leave_policy",
  saveLeaveType: "jew_hrms_mobile.api.save_leave_type",
  getShiftPolicies: "jew_hrms_mobile.api.get_shift_policies",
  saveShiftPolicy: "jew_hrms_mobile.api.save_shift_policy",
  getRegularizations: "jew_hrms_mobile.api.get_regularizations",
  getRegularizationDetail: "jew_hrms_mobile.api.get_regularization_detail",
  decideRegularization: "jew_hrms_mobile.api.decide_regularization",
  applyLateEarly: "jew_hrms_mobile.api.apply_late_early",
  getMyLateEarly: "jew_hrms_mobile.api.get_my_late_early",
  cancelLateEarly: "jew_hrms_mobile.api.cancel_late_early",
  getPendingLateEarly: "jew_hrms_mobile.api.get_pending_late_early",
  getPendingLateEarlyHr: "jew_hrms_mobile.api.get_pending_late_early_hr",
  decideLateEarly: "jew_hrms_mobile.api.decide_late_early",
  requestAttendanceRegularization: "jew_hrms_mobile.api.request_attendance_regularization",
  getMyRegularizations: "jew_hrms_mobile.api.get_my_regularizations",
  requestLeaveCancellation: "jew_hrms_mobile.api.request_leave_cancellation",
  requestLateEarlyCancellation: "jew_hrms_mobile.api.request_late_early_cancellation",
  getPendingCancellations: "jew_hrms_mobile.api.get_pending_cancellations",
  decideLeaveCancellation: "jew_hrms_mobile.api.decide_leave_cancellation",
  decideLateEarlyCancellation: "jew_hrms_mobile.api.decide_late_early_cancellation",
  requestOnDuty: "jew_hrms_mobile.api.request_on_duty",
  getMyOnDuty: "jew_hrms_mobile.api.get_my_on_duty",
  getPendingOnDuty: "jew_hrms_mobile.api.get_pending_on_duty",
  decideOnDuty: "jew_hrms_mobile.api.decide_on_duty",
  // 10 Dec 2026: mark the day(s) of a Leave / Late-Early / On Duty request (Present, Half Day, Absent, Late Coming, Early Going)
  decideRequestDay: "jew_hrms_mobile.api.decide_request_day",
  // 10 Dec 2026: phone binding - Dept Head / HR approve a new phone
  getPendingPhoneRequests: "jew_hrms_mobile.api.get_pending_phone_requests",
  decidePhoneRequest: "jew_hrms_mobile.api.decide_phone_request"
} as const;

type Params = Record<string, unknown>;

const FALLBACK_ERROR = "Something went wrong. Please try again.";

declare global {
  interface Window {
    frappe?: { csrf_token?: string };
  }
}

// 29 Dec 2026: weak 4G / a server restart. "No answer" is not the same as "refused": the app must not throw a signed-in person
// to the login page for it, and must try again by itself.
export const NET_MESSAGE = "Internet is slow. Please check your connection and try again.";
export class NetError extends Error {
  constructor() { super(NET_MESSAGE); this.name = "NetError"; }
}
export const isNetError = (error: unknown): boolean => error instanceof NetError;

// Only calls that read are sent again here; the punch has its own second try on the Mark In screen.
const READ_CALL = /\.(get_\w+|capabilities|my_last_punch_place|check_my_geofence)$/;
const READ_WAITS = [800, 2000, 4000];
const READ_TIMEOUT_MS = 45000;
const pause = (ms: number) => new Promise<void>((done) => window.setTimeout(done, ms));

async function post(method: string, makeBody: () => FormData): Promise<Response> {
  const read = READ_CALL.test(method);
  const waits = read ? READ_WAITS : [];
  let late = 0;   // no answer in time: ask once more, not four times (a busy server must not get more work)
  for (let attempt = 0; ; attempt += 1) {
    // only reads get a time limit: a punch with its photos may need minutes on a weak network
    const abort = read ? new AbortController() : null;
    const timer = abort ? window.setTimeout(() => { late += 1; abort.abort(); }, READ_TIMEOUT_MS) : 0;
    try {
      const response = await fetch(`/api/method/${method}`, {
        method: "POST",
        credentials: "include",
        headers: window.frappe?.csrf_token ? { "X-Frappe-CSRF-Token": window.frappe.csrf_token } : {},
        body: makeBody(),
        signal: abort?.signal
      });
      if (![502, 503, 504].includes(response.status)) return response;
    } catch { /* no connection, or no answer in time */ } finally { window.clearTimeout(timer); }
    if (attempt >= waits.length || late > 1) throw new NetError();
    await pause(waits[attempt]);
  }
}

export async function call<T = any>(method: string, params: Params = {}): Promise<T> {
  const response = await post(method, () => {
    const form = new FormData();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null) form.append(key, typeof value === "object" ? JSON.stringify(value) : String(value));
    });
    return form;
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(cleanErrorMessage(data) || response.statusText || FALLBACK_ERROR);
  }
  const payload = data.message ?? data;
  if (payload && typeof payload === "object" && (payload.ok === false || payload.success === false)) {
    throw new Error(cleanErrorMessage(payload));
  }
  return payload;
}

export async function uploadFile(file: File): Promise<string> {
  const form = new FormData();
  form.append("file", file);
  form.append("is_private", "1");
  const response = await fetch("/api/method/upload_file", {
    method: "POST",
    credentials: "include",
    headers: window.frappe?.csrf_token ? { "X-Frappe-CSRF-Token": window.frappe.csrf_token } : {},
    body: form
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(cleanErrorMessage(data) || response.statusText || FALLBACK_ERROR);
  }
  const fileUrl = data.message?.file_url;
  if (!fileUrl) throw new Error("Upload failed. Please try again.");
  return fileUrl;
}

export async function logout() {
  const response = await fetch("/api/method/logout", {
    method: "POST",
    credentials: "include",
    headers: window.frappe?.csrf_token ? { "X-Frappe-CSRF-Token": window.frappe.csrf_token } : {}
  });
  if (!response.ok) {
    await fetch("/?cmd=web_logout", { credentials: "include" }).catch(() => undefined);
  }
}

export function cleanErrorMessage(error: unknown): string {
  const raw = normalizeError(error);
  if (!raw) return FALLBACK_ERROR;
  if (raw.includes("No Employee is mapped") || raw.includes("Employee is mapped")) {
    return "Employee not linked to current user.";
  }
  if (raw.includes("TypeError") && raw.includes("mark_attendance")) {
    return "Unable to create Employee Checkin. Please contact admin.";
  }
  // Only treat genuine backend permission denials as such. Do NOT flatten
  // device-location/GPS messages (e.g. "enable location", "allow access") into
  // an account-permission error — that misled users into thinking their
  // account/employee lacked permission when GPS simply failed.
  {
    const lower = raw.toLowerCase();
    const isLocationMessage = lower.includes("location") || lower.includes("gps");
    const isBackendPermission =
      lower.includes("not permitted") ||
      lower.includes("do not have permission") ||
      lower.includes("insufficient permission") ||
      lower.includes("permissionerror");
    if (isBackendPermission && !isLocationMessage) {
      return "You do not have permission.";
    }
  }
  if (raw.includes("Traceback") || raw.includes("_server_messages")) return FALLBACK_ERROR;
  return raw.replace(/^frappe\.exceptions\.[A-Za-z]+:\s*/, "").trim() || FALLBACK_ERROR;
}

function normalizeError(error: unknown): string {
  if (!error) return "";
  if (typeof error === "string") return parseServerMessages(error);
  if (error instanceof Error) return parseServerMessages(error.message);
  if (typeof error === "object") {
    const value = error as any;
    return parseServerMessages(value.message || value._server_messages || value.exception || value.error || "");
  }
  return String(error);
}

function parseServerMessages(value: unknown): string {
  if (!value) return "";
  if (typeof value !== "string") {
    if (typeof value === "object") return parseServerMessages((value as any).message || (value as any).title || "");
    return String(value);
  }
  let text = value.trim();
  for (let i = 0; i < 2; i += 1) {
    if (!text || !["[", "{"].includes(text[0])) break;
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed)) {
        text = parsed.map((item) => parseServerMessages(item)).filter(Boolean).join(" ");
      } else {
        text = parseServerMessages(parsed.message || parsed.title || parsed._server_messages || "");
      }
    } catch {
      break;
    }
  }
  return text.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
}
