import { Component, type KeyboardEvent as ReactKeyboardEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { MapContainer, Marker, TileLayer, Circle, useMap, useMapEvents } from "react-leaflet";
import "leaflet/dist/leaflet.css";
import { API, call, cleanErrorMessage, isNetError, logout, uploadFile } from "./api";
import { IconSprite, Ic, BrandMark } from "./icons";
import { LangPicker } from "./LangPicker";
import { getLang, translateText } from "./i18n";

type Caps = {
  can_mark_attendance: boolean;
  can_apply_leave: boolean;
  can_apply_late_early?: boolean;
  can_request_regularization?: boolean;
  can_apply_on_duty?: boolean;
  can_approve_on_duty?: boolean;
  can_register_face: boolean;
  can_self_register_face?: boolean;
  can_approve_face?: boolean;
  can_approve_phone?: boolean;
  can_manage_locations: boolean;
  can_approve_leave: boolean;
  can_approve_late_early?: boolean;
  can_approve_late_early_hr?: boolean;
  can_decide_cancellations?: boolean;
  can_view_admin: boolean;
  can_manage_leave_policy?: boolean;
  can_manage_shift_policy?: boolean;
  can_manage_regularization?: boolean;
  can_view_approvers?: boolean;
  can_view_my_decisions?: boolean;
  can_cancel_team_leave?: boolean;
  my_approvers?: any;
  can_manage_masters?: boolean;
  can_apply_leave_for_others?: boolean;
  is_admin: boolean;
  is_hr?: boolean;
  is_owner?: boolean;
  is_dept_head?: boolean;
  is_attendance_viewer?: boolean;
  approval_level?: string;
};

type View =
  | "dashboard" | "attendance" | "history" | "leave" | "lateEarly" | "regularizationRequest" | "admin" | "face" | "selfFace" | "faceApproval" | "phoneApproval" | "location"
  | "leaveApproval" | "lateEarlyApproval" | "lateEarlyApprovalHr" | "cancellationApproval" | "leavePolicy" | "shiftPolicy" | "regularization" | "employees" | "approvers" | "onDuty" | "onDutyApproval" | "myDecisions" | "teamLeaves" | "staffRequests"
  | "notifications" | "profile" | "settings";

const DENY: Caps = {
  can_mark_attendance: false, can_apply_leave: false, can_apply_late_early: false, can_request_regularization: false, can_register_face: false,
  can_manage_locations: false, can_approve_leave: false, can_approve_late_early: false, can_view_admin: false,
  can_manage_leave_policy: false, can_manage_shift_policy: false, can_manage_regularization: false,
  is_admin: false
};

const REMEMBER_LOGIN_KEY = "jew_hrms_remember_login";
const ADMIN_ACCESS_ROLES = ["JEW HRMS Admin", "JEW HRMS HR", "JEW HRMS Owner"];
const ADMIN_VIEWS: ReadonlySet<View> = new Set<View>(["admin", "face", "location", "leaveApproval", "lateEarlyApproval", "lateEarlyApprovalHr", "cancellationApproval", "leavePolicy", "shiftPolicy", "regularization", "employees", "approvers", "onDutyApproval", "myDecisions", "teamLeaves", "staffRequests"]);

function canAccessAdmin(userRoles: unknown) {
  return Array.isArray(userRoles) && userRoles.some((role) => ADMIN_ACCESS_ROLES.includes(String(role).trim()));
}

function applyAdminRoleVisibility(userCaps: Partial<Caps>, userRoles: unknown): Caps {
  const isDeptHead = Boolean(userCaps.is_dept_head);
  // A department head holds no admin ROLE but the backend flags them; grant them the
  // (backend-scoped) admin panel too. Full admins still come through the role check.
  // 16 Dec 2026: a view-only staff list (server: jew_attendance_viewers) also opens the Admin tab - Employees + Attendance calendar only
  const adminAllowed = canAccessAdmin(userRoles) || isDeptHead || Boolean(userCaps.is_attendance_viewer);
  return {
    ...DENY,
    ...userCaps,
    can_view_admin: adminAllowed,
    can_register_face: adminAllowed && Boolean(userCaps.can_register_face),
    can_manage_locations: adminAllowed && Boolean(userCaps.can_manage_locations),
    can_manage_masters: adminAllowed && Boolean(userCaps.can_manage_masters),
    can_apply_leave_for_others: adminAllowed && Boolean(userCaps.can_apply_leave_for_others),
    can_approve_leave: adminAllowed && Boolean(userCaps.can_approve_leave),
    can_approve_late_early: adminAllowed && Boolean(userCaps.can_approve_late_early),
    can_manage_leave_policy: adminAllowed && Boolean(userCaps.can_manage_leave_policy),
    can_manage_shift_policy: adminAllowed && Boolean(userCaps.can_manage_shift_policy),
    can_manage_regularization: adminAllowed && Boolean(userCaps.can_manage_regularization),
    is_admin: adminAllowed && Boolean(userCaps.is_admin),
    is_hr: adminAllowed && Boolean(userCaps.is_hr),
    is_owner: adminAllowed && Boolean(userCaps.is_owner),
    is_dept_head: isDeptHead
  };
}

function capacitorPlugin(name: string) {
  return (window as any).Capacitor?.Plugins?.[name];
}

// After every Mark In / Mark Out the whole app reloads (camera, photo, screen state and session are fresh), so the next
// punch on this phone always starts from a clean screen.
function reloadAfterPunch() {
  window.setTimeout(() => { try { window.location.reload(); } catch { /* ignore */ } }, 2500);
}
// Install ID of this app / browser (kept in localStorage). It is sent with every punch so HR can see which
// phone a punch came from (Punch audit page). It identifies the install, nothing about the person.
function getDeviceId(): string {
  try {
    let id = localStorage.getItem("jew_hrms_device_id") || "";
    if (!/^D-[0-9A-F]{8}$/.test(id)) {
      const bytes = new Uint8Array(4);
      if (window.crypto?.getRandomValues) window.crypto.getRandomValues(bytes);
      else for (let i = 0; i < 4; i += 1) bytes[i] = Math.floor(Math.random() * 256);
      id = "D-" + Array.from(bytes).map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
      localStorage.setItem("jew_hrms_device_id", id);
    }
    return id;
  } catch { return ""; }
}

function formatTime(value?: string) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value).slice(11, 16) : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatWorkingHours(start?: string, end?: string) {
  if (!start || !end) return "-";
  const inDate = new Date(start);
  const outDate = new Date(end);
  if (Number.isNaN(inDate.getTime()) || Number.isNaN(outDate.getTime())) return "-";
  const minutes = Math.max(0, Math.round((outDate.getTime() - inDate.getTime()) / 60000));
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

function hasActiveFrappeUserCookie() {
  return document.cookie.split(";").some((part) => {
    const [key, value] = part.trim().split("=");
    return key === "user_id" && decodeURIComponent(value || "") !== "Guest";
  });
}

function today() {
  return new Date().toISOString().slice(0, 10);
}
// Today on the phone's own clock (IST), as YYYY-MM-DD - the default date of every request form.
function localToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

// Current time in India (IST) regardless of device timezone.
function istNow() {
  return new Date(new Date().toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));
}
function greeting() {
  const h = istNow().getHours();
  if (h < 12) return "Good morning";
  if (h < 17) return "Good afternoon";
  if (h < 21) return "Good evening";
  return "Good night";
}
// Open a link outside the app: in the Capacitor APK a navigation to another host is handed to Android
// (ACTION_VIEW - WhatsApp's own app links take over); in a normal browser it opens a new tab.
function openExternal(url: string) {
  const native = !!(window as any).Capacitor?.isNativePlatform?.();
  if (native) { window.location.href = url; return; }
  const w = window.open(url, "_blank", "noopener");
  if (!w) window.location.href = url;
}
// Copy to the clipboard: the synchronous way first (stays inside the tap gesture), then the async API.
async function copyText(text: string): Promise<boolean> {
  try {
    const ta = document.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.cssText = "position:fixed;top:0;left:0;opacity:0;pointer-events:none";
    document.body.appendChild(ta); ta.focus(); ta.select(); ta.setSelectionRange(0, text.length);
    const ok = document.execCommand("copy"); document.body.removeChild(ta);
    if (ok) return true;
  } catch { /* fall through */ }
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}
function WhatsAppSheet({ wa, flash, onClose, heading }: { wa: { text: string; group_url: string }; flash: (title: string, msg: string) => void; onClose: () => void; heading?: string }) {
  const shareUrl = "https://wa.me/?text=" + encodeURIComponent(wa.text);
  const toGroup = async () => {
    const copied = await copyText(wa.text);
    if (copied) { flash("Message copied", "Paste it in the group and tap Send."); openExternal(wa.group_url); return; }
    // Could not reach the clipboard: open WhatsApp's share screen instead, where the text is already filled in.
    flash("Opening WhatsApp", "Choose the leave group and tap Send.");
    openExternal(shareUrl);
  };
  const share = () => openExternal(shareUrl);
  return createPortal(
    <div className="sheet-layer" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="sheet" role="dialog" aria-modal="true" aria-label="Send to WhatsApp group">
        <div className="sheet-head"><strong>{heading || "Send to WhatsApp group"}</strong><button className="ibtn" type="button" aria-label="Close" onClick={onClose}><Ic name="close" /></button></div>
        <div className="sheet-body">
          <div style={{ fontSize: 12.5, color: "var(--muted)", marginBottom: 8 }}>Post this in the leave group so everyone knows.</div>
          <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", fontSize: 13, lineHeight: 1.55, padding: "11px 13px", borderRadius: 12, border: "1px solid var(--hair)", background: "var(--bg2, rgba(0,0,0,.03))", userSelect: "text" }}>{wa.text}</div>
          <div style={{ display: "grid", gap: 10, marginTop: 14 }}>
            <button className="btn ok" type="button" onClick={toGroup}><Ic name="copy" /> Copy message &amp; open group</button>
            <button className="btn ghost" type="button" onClick={share}><Ic name="send" /> Share on WhatsApp instead</button>
            <button className="btn ghost" type="button" onClick={onClose}>Skip</button>
          </div>
          <div style={{ fontSize: 11.5, color: "var(--faint)", marginTop: 10 }}>The message is copied and the group opens - paste it there and tap Send.</div>
        </div>
      </div>
    </div>, document.body);
}
// "Send to WhatsApp group" for On Duty / Late-Early / Regularization: same sheet as leave requests.
function useRequestWhatsApp(kind: string, flash: (title: string, msg: string) => void) {
  const [waShare, setWaShare] = useState<any>(null);
  const [waBusy, setWaBusy] = useState<string | null>(null);
  const openWa = async (name: string, kindOverride?: string) => {
    if (waBusy) return;
    setWaBusy(name);
    try {
      const r: any = await call(API.getRequestWhatsapp, { kind: kindOverride || kind, name });
      if (r?.whatsapp?.text) setWaShare(r.whatsapp);
    } catch (error) { flash("WhatsApp", cleanErrorMessage(error)); } finally { setWaBusy(null); }
  };
  return { waShare, setWaShare, openWa, waBusy };
}
function WaButton({ onClick, busy, label }: { onClick: () => void; busy?: boolean; label?: string }) {
  return <button className="ibtn" type="button" aria-label={label || "Send to WhatsApp group"} title={label || "Send to WhatsApp group"} disabled={busy}
    style={{ flex: "none", color: "#15916A" }} onClick={(e) => { e.stopPropagation(); onClick(); }}><Ic name="send" /></button>;
}
// Display dates as dd/mm/yyyy across the app.
function fmtDMY(value?: string) {
  if (!value) return "";
  const str = String(value);
  const iso = str.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (iso) return `${iso[3]}/${iso[2]}/${iso[1]}`;
  const d = new Date(str);
  if (Number.isNaN(d.getTime())) return str;
  return `${String(d.getDate()).padStart(2, "0")}/${String(d.getMonth() + 1).padStart(2, "0")}/${d.getFullYear()}`;
}

// Convert a native <input type="time"> value ("HH:MM", 24-hour) into a
// friendly 12-hour label for display in explanations/emails.
function fmtTime12(value?: string) {
  if (!value) return "";
  const m = String(value).match(/^(\d{1,2}):(\d{2})/);
  if (!m) return value;
  let h = parseInt(m[1], 10);
  const min = m[2];
  const suffix = h >= 12 ? "PM" : "AM";
  h = h % 12;
  if (h === 0) h = 12;
  return `${h}:${min} ${suffix}`;
}

// Collapse options that share a display label (the site has duplicate leave
// types like "CL" and "Casual Leave" both showing as "Casual Leave").
function dedupeByLabel(options: any[]) {
  const seen = new Set<string>();
  const out: any[] = [];
  for (const o of options) {
    const key = String(o.label ?? o.value ?? "").trim().toLowerCase();
    if (!key || seen.has(key)) continue;
    seen.add(key);
    out.push(o);
  }
  return out;
}

// Short-code leave types that duplicate a full-name type on this site
// (e.g. "CL" == "Casual Leave"). Hidden from pickers/balances so each leave
// shows once. Consolidating these in Frappe is the proper long-term fix.
const HIDDEN_LEAVE_TYPES = new Set(["CL", "SL", "PL", "LWP"]);

// Casual Leave is capped at CASUAL_LEAVE_MONTHLY_CAP days per calendar month
// (enforced server-side too — see api.py _check_casual_monthly_cap). A single
// request longer than the cap can never succeed, so it's disabled client-side
// rather than letting the employee hit a submit-time error.
const CASUAL_LEAVE_MONTHLY_CAP = 2;

// Build the leave-type picker options, mirroring the Desk Leave Application's
// leave_type link field (ALL leave types are selectable). The backend
// (get_leave_dashboard) returns `selectable_types` already ordered
// allocated-first, each annotated with the live remaining balance, an
// `unlimited` (is_lwp) flag, or `has_allocation:false` for types the employee
// isn't allocated. That annotation becomes the option sub-label. If the list is
// unavailable (older backend), fall back to the full Leave Type list minus the
// duplicate short-code records. `requestedDays` (from the From/To picked so
// far) disables Casual Leave once the request would exceed the monthly cap.
function buildLeaveTypeOptions(selectable: any[], allTypes: any[], requestedDays?: number) {
  const src = (selectable && selectable.length)
    ? selectable
    : (allTypes || [])
        .filter((t: any) => !HIDDEN_LEAVE_TYPES.has(t.name))
        .map((t: any) => ({ leave_type: t.name, leave_type_name: t.leave_type_name || t.name, is_lwp: t.is_lwp, unlimited: !!t.is_lwp, balance: null, has_allocation: undefined }));
  return src.map((t: any) => {
    const n = Number(t.balance);
    const isCasual = String(t.leave_type_name || t.leave_type || "").toLowerCase() === "casual leave";
    const overCasualCap = isCasual && Number(requestedDays || 0) > CASUAL_LEAVE_MONTHLY_CAP;
    const base = t.unlimited
      ? "No balance limit"
      : (t.balance != null && !Number.isNaN(n)
          ? `${n} day${n === 1 ? "" : "s"} left`
          : (t.has_allocation === false ? "No allocation — ask HR" : ""));
    const disabled = !!t.disabled || overCasualCap;
    const desc = overCasualCap ? `Max ${CASUAL_LEAVE_MONTHLY_CAP} days at a time` : (disabled ? `${base || "0 days left"} · not available` : base);
    return { value: t.leave_type, label: t.leave_type_name || t.leave_type, description: desc, disabled };
  });
}

// Primary tab views: show the bottom tab bar (and use tab-height padding).
// All other views are sub-screens: hide the tab bar + show a back button.
const TAB_VIEWS: ReadonlySet<View> = new Set<View>(["dashboard", "attendance", "history", "leave", "admin", "profile"]);

const navMeta: Record<View, { title: string; sub: string; nav?: string; back?: boolean }> = {
  dashboard: { title: "JEW HRMS", sub: "Jain Engineering Works", nav: "dashboard" },
  attendance: { title: "Attendance", sub: "Mark in / out", nav: "attendance" },
  history: { title: "Attendance calendar", sub: "Day-wise view & records", nav: "attendance", back: true },
  leave: { title: "Leave", sub: "Apply & track", nav: "leave" },
  lateEarly: { title: "Late / Early", sub: "Apply & track", nav: "attendance", back: true },
  onDuty: { title: "On Duty", sub: "Apply & track", nav: "attendance", back: true },
  onDutyApproval: { title: "On Duty approval", sub: "Approve/reject requests", nav: "admin", back: true },
  regularizationRequest: { title: "Regularization", sub: "Request & track", nav: "attendance", back: true },
  admin: { title: "Admin", sub: "Manager access", nav: "admin" },
  face: { title: "Face register", sub: "Enroll template", nav: "admin", back: true },
  selfFace: { title: "My face", sub: "Register for approval", nav: "profile", back: true },
  faceApproval: { title: "Face approvals", sub: "Approve employee photos", nav: "admin", back: true },
  phoneApproval: { title: "Phone approvals", sub: "Approve new phones for attendance", nav: "admin", back: true },
  location: { title: "Geofence", sub: "Work sites", nav: "admin", back: true },
  leaveApproval: { title: "Leave approval", sub: "Pending requests", nav: "admin", back: true },
  lateEarlyApproval: { title: "Late/Early approval", sub: "Pending requests", nav: "admin", back: true },
  lateEarlyApprovalHr: { title: "Late/Early — HR approval", sub: "Final sign-off", nav: "admin", back: true },
  cancellationApproval: { title: "Cancellations", sub: "Approve/reject requests", nav: "admin", back: true },
  leavePolicy: { title: "Leave policy", sub: "Leave types", nav: "admin", back: true },
  shiftPolicy: { title: "Shift policy", sub: "Attendance rules", nav: "admin", back: true },
  regularization: { title: "Regularization", sub: "Pending review", nav: "admin", back: true },
  employees: { title: "Employees", sub: "Directory", nav: "admin", back: true },
  approvers: { title: "Approvers", sub: "Who approves what", nav: "admin", back: true },
  myDecisions: { title: "My decisions", sub: "Monthly summary", nav: "admin", back: true },
  teamLeaves: { title: "Staff leaves", sub: "View & cancel", nav: "admin", back: true },
  staffRequests: { title: "Staff requests", sub: "View only", nav: "admin", back: true },
  notifications: { title: "Notifications", sub: "Alerts & reminders", nav: "dashboard", back: true },
  profile: { title: "Profile", sub: "My details", nav: "profile" },
  settings: { title: "Settings", sub: "Preferences", nav: "profile", back: true }
};

function toastText(code?: string) {
  const map: Record<string, string> = {
    face_not_registered: "Face is not registered for this employee.",
    face_not_matched: "Face did not match the registered template.",
    outside_location: "You are outside the assigned attendance location.",
    already_marked: "Attendance is already marked or the sequence is invalid.",
    permission_denied: "You do not have permission for this action.",
    success: "Done."
  };
  return map[code || ""] || "Action completed.";
}

function useActionRunner(flash: (title: string, msg: string) => void) {
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const runAction = async <T,>(
    key: string,
    action: () => Promise<T>,
    options: { successTitle?: string; successMessage?: string; errorTitle?: string } = {}
  ): Promise<T | null> => {
    if (busyAction) return null;
    setBusyAction(key);
    try {
      const result: any = await action();
      if (options.successTitle) flash(options.successTitle, options.successMessage || result?.message || "Done.");
      return result;
    } catch (error) {
      flash(options.errorTitle || "Action failed", cleanErrorMessage(error));
      return null;
    } finally {
      setBusyAction(null);
    }
  };
  return { busyAction, runAction, isBusy: (key: string) => busyAction === key, isAnyBusy: Boolean(busyAction) };
}

function PickLocation({ onPick }: { onPick: (lat: number, lng: number) => void }) {
  useMapEvents({ click: (event: any) => onPick(event.latlng.lat, event.latlng.lng) });
  return null;
}

function MapRecenter({ center }: { center: [number, number] }) {
  const map = useMap();
  useEffect(() => {
    map.setView(center, Math.max(map.getZoom(), 15), { animate: true });
  }, [center[0], center[1], map]);
  return null;
}

export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    if (this.state.failed) {
      return (
        <div className="shell center"><IconSprite />
          <div className="app-error"><Ic name="close" style={{ width: 26, height: 26, color: "var(--err)" }} /><h2>Unable to load JEW HRMS.</h2><p>Please refresh or contact admin.</p></div>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function App() {
  const [theme, setTheme] = useState(localStorage.getItem("jew-theme") || "light");
  const [loggedIn, setLoggedIn] = useState<boolean | null>(null);
  const [offline, setOffline] = useState(false);   // the server did not answer while the app was opening (weak network / restart)
  const [view, setView] = useState<View>("dashboard");
  const [viewStack, setViewStack] = useState<View[]>([]);
  const [menuOpen, setMenuOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [caps, setCaps] = useState<Caps>(DENY);
  const [session, setSession] = useState<any>(null);
  const [dashboard, setDashboard] = useState<any>(null);
  const [profile, setProfile] = useState<any>(null);
  const [history, setHistory] = useState<any>(null);
  const [leaveData, setLeaveData] = useState<any>({});
  const [lateEarlyData, setLateEarlyData] = useState<any>({});
  const [onDutyData, setOnDutyData] = useState<any>({});
  const [myRegularizations, setMyRegularizations] = useState<any>({});
  const [adminData, setAdminData] = useState<any>({});
  const [selectedEmployee, setSelectedEmployee] = useState("");
  const [notifications, setNotifications] = useState<any[]>([]);
  const [toast, setToast] = useState<{ title: string; msg: string } | null>(null);
  const [cameraActive, setCameraActive] = useState(false);
  const lastBackRef = useRef(0);
  const deepLinkHandledRef = useRef(false);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("jew-theme", theme);
    const StatusBar = capacitorPlugin("StatusBar");
    StatusBar?.setOverlaysWebView?.({ overlay: false }).catch?.(() => undefined);
    StatusBar?.setBackgroundColor?.({ color: theme === "dark" ? "#0A0D13" : "#F3F4F7" }).catch?.(() => undefined);
    StatusBar?.setStyle?.({ style: theme === "dark" ? "LIGHT" : "DARK" }).catch?.(() => undefined);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#0A0D13" : "#5C4DE6");
  }, [theme]);

  const flash = (title: string, msg: string) => {
    setToast({ title, msg });
    window.setTimeout(() => setToast(null), 3200);
  };

  const resetSessionState = () => {
    window.dispatchEvent(new Event("jew-hrms-stop-camera"));
    window.dispatchEvent(new Event("jew-hrms-close-attendance-verify"));
    setSession(null); setDashboard(null); setProfile(null); setHistory(null);
    setLeaveData({}); setLateEarlyData({}); setOnDutyData({}); setMyRegularizations({}); setAdminData({}); setSelectedEmployee(""); setNotifications([]);
    setCaps(DENY); setView("dashboard"); setViewStack([]); setMenuOpen(false);
    setRefreshing(false); setCameraActive(false);
  };

  const loadBase = async (force = false) => {
    if (!force && !hasActiveFrappeUserCookie()) {
      resetSessionState(); setLoggedIn(false); return;
    }
    try {
      const user = await call(API.getSessionUser, { device_id: getDeviceId() });
      const c = await call<Caps>(API.capabilities);
      setSession(user);
      setCaps(applyAdminRoleVisibility(c, user?.roles));
      setLoggedIn(true); setOffline(false);
      try { setDashboard(await call(API.getDashboard)); } catch { setDashboard(null); }
    } catch (error) {
      // 29 Dec 2026: no answer is not "logged out" - keep the session and connect again (this used to open the login page)
      if (isNetError(error)) { setOffline(true); return; }
      resetSessionState(); setLoggedIn(false); setOffline(false);
      // login lock: this session was on a phone / browser that is not the employee's registered phone - the server logged it out
      const m = cleanErrorMessage(error);
      if (/registered phone|registered to another employee/i.test(m)) flash("Login blocked", m);
    }
  };

  const handleLogout = async () => {
    try {
      await logout(); resetSessionState(); setLoggedIn(false);
      flash("Logged out", "You have returned to JEW HRMS login.");
    } catch (error) {
      flash("Logout failed", cleanErrorMessage(error));
    }
  };

  useEffect(() => { loadBase(); }, []);

  const loadViewData = async (next: View) => {
    if (ADMIN_VIEWS.has(next) && !caps.can_view_admin) return;
    if (next === "dashboard") setDashboard(await call(API.getDashboard));
    if (next === "attendance") {
      const status = await call(API.getTodayAttendanceStatus);
      setAdminData((prev: any) => ({ ...prev, attendanceStatus: status }));
    }
    if (next === "history") setHistory(await call(API.getAttendanceHistory));
    if (next === "leave") {
      const calls: Promise<any>[] = [call(API.getLeaveTypes), call(API.getLeaveDashboard), call(API.getMyLeaves)];
      if (caps.can_view_admin) calls.push(call(API.getEmployeeList));
      // Load each part independently - one failing call must not blank out the whole leave
      // form (it used to: a single rejected request left the Leave type picker empty).
      const settled = await Promise.allSettled(calls);
      if (settled.every((r) => r.status === "rejected")) throw (settled[0] as PromiseRejectedResult).reason;
      const val = (r: any) => (r && r.status === "fulfilled" ? r.value : {});
      const [types, dash, mine, employees] = settled.map(val);
      setLeaveData({ types: types.leave_types || [], selectable: dash.selectable_types || [], balances: dash.balances || [], leaves: mine.leaves || [], employees: employees?.employees || [] });
    }
    if (next === "lateEarly") {
      const mine = await call(API.getMyLateEarly);
      setLateEarlyData({ applications: mine.applications || [], shift: mine.shift || null });
    }
    if (next === "onDuty") {
      const mine = await call(API.getMyOnDuty);
      // On Duty approvers (e.g. a Department Head) also get the requests waiting for them right here, with Approve / Reject
      let pendingOD: any[] = [];
      if (caps.can_approve_on_duty) { try { pendingOD = (await call(API.getPendingOnDuty)).requests || []; } catch { pendingOD = []; } }
      setOnDutyData({ requests: mine.requests || [], pending: pendingOD });
    }
    if (next === "onDutyApproval" && caps.can_approve_on_duty) {
      const pending = await call(API.getPendingOnDuty);
      setAdminData((prev: any) => ({ ...prev, pendingOnDuty: pending.requests || [] }));
    }
    if (next === "regularizationRequest") {
      const mine = await call(API.getMyRegularizations);
      setMyRegularizations({ regularizations: mine.regularizations || [], needs_reason: mine.needs_reason || [] });
    }
    if (next === "profile") setProfile((await call(API.getEmployeeProfile)).employee_profile);
    if (next === "notifications") setNotifications((await call(API.getNotifications)).notifications || []);
    if (next === "admin") {
      setDashboard(await call(API.getDashboard));
      try {
        const ol = await call(API.getOnLeaveToday);
        setAdminData((prev: any) => ({ ...prev, onLeave: ol.on_leave || [], onLeaveCount: ol.count ?? (ol.on_leave || []).length }));
      } catch {
        // Endpoint may not be live until the bench is restarted; fail soft.
        setAdminData((prev: any) => ({ ...prev, onLeave: [], onLeaveCount: 0 }));
      }
    }
    if (next === "face" && caps.can_register_face) {
      const employees = await call(API.getEmployeeList);
      setAdminData((prev: any) => ({ ...prev, employees: employees.employees }));
    }
    if (next === "faceApproval" && caps.can_approve_face) {
      const fa = await call(API.getPendingFaceApprovals);
      setAdminData((prev: any) => ({ ...prev, faceApprovals: fa.requests || [] }));
    }
    if (next === "phoneApproval" && caps.can_approve_phone) {
      const pr = await call(API.getPendingPhoneRequests);
      setAdminData((prev: any) => ({ ...prev, phoneRequests: pr.requests || [] }));
    }
    if (next === "location" && caps.can_manage_locations) {
      const locations = await call(API.getLocations);
      const employees = await call(API.getEmployeeList);
      let staffLocations: any[] | null = null;
      try { staffLocations = (await call(API.getStaffLocations)).staff || []; } catch { staffLocations = null; }   // fail soft
      setAdminData((prev: any) => ({ ...prev, locations: locations.locations, employees: employees.employees, staffLocations }));
    }
    if (next === "employees" && caps.can_view_admin) {
      const employees = await call(API.getEmployeeList);
      setAdminData((prev: any) => ({ ...prev, employees: employees.employees }));
    }
    if (next === "approvers" && caps.can_view_approvers) {
      const overview = await call(API.getApproversOverview);
      setAdminData((prev: any) => ({ ...prev, approvers: overview }));
    }
    if (next === "leaveApproval" && caps.can_approve_leave) {
      const pending = await call(API.getPendingLeaves);
      setAdminData((prev: any) => ({ ...prev, pendingLeaves: pending.leaves }));
    }
    if (next === "lateEarlyApproval" && caps.can_approve_late_early) {
      const pending = await call(API.getPendingLateEarly);
      setAdminData((prev: any) => ({ ...prev, pendingLateEarly: pending.applications }));
    }
    if (next === "lateEarlyApprovalHr" && caps.can_approve_late_early_hr) {
      const pending = await call(API.getPendingLateEarlyHr);
      setAdminData((prev: any) => ({ ...prev, pendingLateEarlyHr: pending.applications }));
    }
    if (next === "cancellationApproval" && caps.can_decide_cancellations) {
      const pending = await call(API.getPendingCancellations);
      setAdminData((prev: any) => ({ ...prev, pendingCancelLeaves: pending.leaves, pendingCancelLateEarly: pending.late_early }));
    }
    if (next === "leavePolicy" && caps.can_manage_leave_policy) {
      const policy = await call(API.getLeavePolicy);
      setAdminData((prev: any) => ({ ...prev, leaveTypes: policy.leave_types }));
    }
    if (next === "shiftPolicy" && caps.can_manage_shift_policy) {
      const policies = await call(API.getShiftPolicies);
      setAdminData((prev: any) => ({ ...prev, shiftPolicies: policies.policies }));
    }
    if (next === "regularization" && caps.can_manage_regularization) {
      const regs = await call(API.getRegularizations);
      setAdminData((prev: any) => ({ ...prev, regularizations: regs.regularizations }));
    }
  };

  const open = async (next: View, options: { replace?: boolean; silent?: boolean } = {}) => {
    if (ADMIN_VIEWS.has(next) && !caps.can_view_admin) {
      flash("Not permitted", "You do not have access to this admin screen.");
      if (view !== "dashboard") { setView("dashboard"); setViewStack([]); }
      return;
    }
    if (next === "face" && !caps.can_register_face) { flash("Not permitted", "You do not have access to face registration."); return; }
    if (next === "selfFace" && !caps.can_self_register_face) { flash("Not permitted", "Face self-registration is not enabled for you."); return; }
    if (next === "faceApproval" && !caps.can_approve_face) { flash("Not permitted", "You do not have access to face approvals."); return; }
    if (next === "phoneApproval" && !caps.can_approve_phone) { flash("Not permitted", "You do not have access to phone approvals."); return; }
    if (next === "location" && !caps.can_manage_locations) { flash("Not permitted", "You do not have access to location setup."); return; }
    if (next === "employees" && !caps.can_view_admin) { flash("Not permitted", "You do not have access to employee list."); return; }
    if (next === "approvers" && !caps.can_view_approvers) { flash("Not permitted", "You do not have access to this admin screen."); return; }
    if (next === "leaveApproval" && !caps.can_approve_leave) { flash("Not permitted", "You do not have approval permission."); return; }
    if (next === "lateEarlyApproval" && !caps.can_approve_late_early) { flash("Not permitted", "You do not have approval permission."); return; }
    if (next === "lateEarlyApprovalHr" && !caps.can_approve_late_early_hr) { flash("Not permitted", "You do not have approval permission."); return; }
    if (next === "cancellationApproval" && !caps.can_decide_cancellations) { flash("Not permitted", "You do not have approval permission."); return; }
    if (next === "leavePolicy" && !caps.can_manage_leave_policy) { flash("Not permitted", "You do not have access to leave policy."); return; }
    if (next === "shiftPolicy" && !caps.can_manage_shift_policy) { flash("Not permitted", "You do not have access to shift policy."); return; }
    if (next === "regularization" && !caps.can_manage_regularization) { flash("Not permitted", "You do not have access to regularization."); return; }
    setMenuOpen(false);
    if (!options.replace && next !== view) setViewStack((stack) => [...stack, view].slice(-12));
    setView(next);
    try { await loadViewData(next); }
    catch (error: any) { if (!options.silent) flash("Unable to load", cleanErrorMessage(error)); }
  };

  const goBack = () => {
    if (cameraActive) {
      window.dispatchEvent(new Event("jew-hrms-stop-camera"));
      window.dispatchEvent(new Event("jew-hrms-close-attendance-verify"));
      setCameraActive(false); return;
    }
    if (menuOpen) { setMenuOpen(false); return; }
    if (viewStack.length) {
      const previous = viewStack[viewStack.length - 1];
      setViewStack((stack) => stack.slice(0, -1));
      open(previous, { replace: true, silent: true }); return;
    }
    if (view !== "dashboard") { open("dashboard", { replace: true, silent: true }); return; }
    const now = Date.now();
    if (now - lastBackRef.current < 2000) { capacitorPlugin("App")?.exitApp?.(); return; }
    lastBackRef.current = now;
    flash("Exit", "Press back again to exit.");
  };

  const refreshCurrent = async () => {
    setRefreshing(true);
    try { await loadViewData(view); }
    catch (error) { flash("Unable to refresh", cleanErrorMessage(error)); }
    finally { setRefreshing(false); }
  };

  useEffect(() => {
    const AppPlugin = capacitorPlugin("App");
    let handle: any;
    AppPlugin?.addListener?.("backButton", () => goBack())?.then?.((listener: any) => { handle = listener; });
    return () => { handle?.remove?.(); };
  }, [cameraActive, menuOpen, view, viewStack]);

  useEffect(() => {
    if (loggedIn && ADMIN_VIEWS.has(view) && !caps.can_view_admin) {
      setView("dashboard"); setViewStack([]);
      flash("Not permitted", "You do not have access to this admin screen.");
    }
  }, [caps.can_view_admin, loggedIn, view]);

  // Deep link from a notification email (e.g. "?view=regularization&name=abc123") -
  // land straight on that ONE request, not the dashboard and not the whole pending
  // queue. Runs once, after caps are actually loaded (a stale `caps` read right after
  // login would wrongly look like "not permitted").
  useEffect(() => {
    if (!loggedIn || deepLinkHandledRef.current) return;
    deepLinkHandledRef.current = true;
    const params = new URLSearchParams(window.location.search);
    const target = params.get("view") as View | null;
    const targetName = params.get("name");
    if (!target || target === "dashboard") return;
    window.history.replaceState(null, "", window.location.pathname);
    if (target === "regularization" && targetName) {
      if (!caps.can_manage_regularization) { flash("Not permitted", "You do not have access to this admin screen."); return; }
      (async () => {
        try {
          const detail = await call(API.getRegularizationDetail, { name: targetName });
          setAdminData((prev: any) => ({ ...prev, regularizations: [detail.regularization] }));
          setMenuOpen(false);
          setViewStack((stack) => [...stack, view].slice(-12));
          setView(target);
        } catch (error: any) { flash("Unable to load", cleanErrorMessage(error)); }
      })();
      return;
    }
    open(target, { replace: true });
  }, [loggedIn, caps]);

  const navItems = useMemo(() => {
    return [
      { id: "dashboard", label: "Home", icon: "home", view: "dashboard" as View, show: true },
      { id: "attendance", label: "Attend", icon: "clock", view: "attendance" as View, show: caps.can_mark_attendance },
      { id: "leave", label: "Leave", icon: "leaf", view: "leave" as View, show: caps.can_apply_leave },
      { id: "admin", label: "Admin", icon: "shield", view: "admin" as View, show: caps.can_view_admin },
      { id: "profile", label: "Profile", icon: "user", view: "profile" as View, show: true }
    ].filter((i) => i.show);
  }, [caps.can_mark_attendance, caps.can_apply_leave, caps.can_view_admin]);

  if (offline && !loggedIn) {
    return <><IconSprite /><SlowNetwork retry={() => loadBase(true)} signIn={() => { setOffline(false); setLoggedIn(false); }} /></>;
  }
  if (loggedIn === null) {
    return <div className="shell center"><IconSprite /><div className="loader">Loading JEW HRMS…<SlowHint /></div></div>;
  }
  if (!loggedIn) {
    return <><IconSprite /><Login onDone={() => loadBase(true)} flash={flash} /></>;
  }

  const meta = navMeta[view];
  const showTabs = TAB_VIEWS.has(view);
  const canBack = !showTabs || Boolean(meta.back);

  return (
    <ErrorBoundary>
      <IconSprite />
      <div className="shell">
        <header className="topbar">
          {canBack
            ? <button className="back" onClick={goBack} aria-label="Back"><Ic name="chevron" /></button>
            : <button className="ibtn plain" onClick={() => setMenuOpen(true)} aria-label="Menu"><Ic name="menu" style={{ width: 22, height: 22 }} /></button>}
          <div className="brand">
            <span className="mark"><BrandMark /></span>
            <span className="brand-t"><strong>{meta.title}</strong><span>{meta.sub}</span></span>
          </div>
          <div className="top-actions">
            <button className="ibtn" onClick={() => setTheme(theme === "dark" ? "light" : "dark")} aria-label="Theme"><Ic name={theme === "dark" ? "sun" : "moon"} /></button>
            <button className="ibtn" onClick={() => open("notifications")} aria-label="Notifications"><Ic name="bell" /><span className="dot" /></button>
          </div>
        </header>

        <PullToRefresh onRefresh={refreshCurrent} refreshing={refreshing}>
          <main className={`page ${showTabs ? "" : "noTab"}`}>
            {view === "dashboard" && <Dashboard data={dashboard} open={open} caps={caps} flash={flash} session={session} recheck={() => loadBase(true)} />}
            {view === "attendance" && <Attendance flash={flash} open={open} caps={caps} initialStatus={adminData.attendanceStatus} onCameraActiveChange={setCameraActive} onMarked={async () => { const [dash, status] = await Promise.all([call(API.getDashboard), call(API.getTodayAttendanceStatus)]); setDashboard(dash); setAdminData((prev: any) => ({ ...prev, attendanceStatus: status })); }} />}
            {view === "history" && <History data={history} caps={caps} flash={flash} />}
            {view === "leave" && <Leave data={leaveData} caps={caps} flash={flash} me={session?.employee} reload={() => open("leave")} />}
            {view === "lateEarly" && <LateEarly data={lateEarlyData} flash={flash} reload={() => open("lateEarly")} caps={caps} />}
            {view === "onDuty" && <OnDuty data={onDutyData} flash={flash} reload={() => open("onDuty")} caps={caps} />}
            {view === "onDutyApproval" && (caps.can_view_admin && caps.can_approve_on_duty ? <OnDutyApproval requests={adminData.pendingOnDuty || []} flash={flash} reload={() => open("onDutyApproval")} /> : <NotPermitted />)}
            {view === "regularizationRequest" && <RegularizationRequest data={myRegularizations} flash={flash} reload={() => open("regularizationRequest")} caps={caps} />}
            {view === "myDecisions" && (caps.can_view_my_decisions ? <MyDecisions flash={flash} /> : <NotPermitted />)}
            {view === "teamLeaves" && (caps.can_cancel_team_leave ? <TeamLeaves flash={flash} /> : <NotPermitted />)}
            {view === "staffRequests" && (caps.is_attendance_viewer ? <StaffRequests flash={flash} /> : <NotPermitted />)}
            {view === "admin" && (caps.can_view_admin ? <Admin open={open} caps={caps} data={adminData} /> : <NotPermitted />)}
            {view === "face" && (caps.can_view_admin && caps.can_register_face ? <FaceAdmin employees={adminData.employees || []} flash={flash} selectedEmployee={selectedEmployee} onCameraActiveChange={setCameraActive} /> : <NotPermitted />)}
            {view === "selfFace" && (caps.can_self_register_face ? <SelfFace flash={flash} me={session?.employee} onCameraActiveChange={setCameraActive} /> : <NotPermitted />)}
            {view === "faceApproval" && (caps.can_approve_face ? <FaceApproval requests={adminData.faceApprovals || []} flash={flash} reload={() => open("faceApproval")} /> : <NotPermitted />)}
            {view === "phoneApproval" && (caps.can_approve_phone ? <PhoneApproval requests={adminData.phoneRequests || []} flash={flash} reload={() => open("phoneApproval")} /> : <NotPermitted />)}
            {view === "location" && (caps.can_view_admin && caps.can_manage_locations ? <LocationAdmin data={adminData} setData={setAdminData} flash={flash} reload={() => open("location")} caps={caps} /> : <NotPermitted />)}
            {view === "leaveApproval" && (caps.can_view_admin && caps.can_approve_leave ? <LeaveApproval leaves={adminData.pendingLeaves || []} flash={flash} reload={() => open("leaveApproval")} /> : <NotPermitted />)}
            {view === "lateEarlyApproval" && (caps.can_view_admin && caps.can_approve_late_early ? <LateEarlyApproval items={adminData.pendingLateEarly || []} flash={flash} reload={() => open("lateEarlyApproval")} /> : <NotPermitted />)}
            {view === "lateEarlyApprovalHr" && (caps.can_view_admin && caps.can_approve_late_early_hr ? <LateEarlyApproval items={adminData.pendingLateEarlyHr || []} flash={flash} reload={() => open("lateEarlyApprovalHr")} /> : <NotPermitted />)}
            {view === "cancellationApproval" && (caps.can_view_admin && caps.can_decide_cancellations ? <CancellationApproval leaves={adminData.pendingCancelLeaves || []} lateEarly={adminData.pendingCancelLateEarly || []} flash={flash} reload={() => open("cancellationApproval")} /> : <NotPermitted />)}
            {view === "leavePolicy" && (caps.can_view_admin && caps.can_manage_leave_policy ? <LeavePolicy types={adminData.leaveTypes || []} flash={flash} reload={() => open("leavePolicy")} /> : <NotPermitted />)}
            {view === "shiftPolicy" && (caps.can_view_admin && caps.can_manage_shift_policy ? <ShiftPolicy policies={adminData.shiftPolicies || []} flash={flash} reload={() => open("shiftPolicy")} /> : <NotPermitted />)}
            {view === "regularization" && (caps.can_view_admin && caps.can_manage_regularization ? <Regularization items={adminData.regularizations || []} flash={flash} reload={() => open("regularization")} /> : <NotPermitted />)}
            {view === "employees" && (caps.can_view_admin ? <Employees employees={adminData.employees || []} open={open} selectEmployee={setSelectedEmployee} /> : <NotPermitted />)}
            {view === "approvers" && (caps.can_view_approvers ? <Approvers data={adminData.approvers || {}} /> : <NotPermitted />)}
            {view === "notifications" && <Notifications items={notifications} />}
            {view === "profile" && <Profile profile={profile} open={open} caps={caps} onLogout={handleLogout} />}
            {view === "settings" && <Settings theme={theme} setTheme={setTheme} onLogout={handleLogout} />}
          </main>
        </PullToRefresh>

        {showTabs && <nav className="tabbar">
          {navItems.map((item) => (
            <button key={item.id} className={`tab ${meta.nav === item.id ? "on" : ""}`} onClick={() => open(item.view)}>
              <Ic name={item.icon} style={{ width: 22, height: 22 }} /><span>{item.label}</span>
            </button>
          ))}
        </nav>}

        <MenuDrawer open={menuOpen} caps={caps} active={view} session={session} openView={open} onClose={() => setMenuOpen(false)} onLogout={handleLogout} />
        {toast && <div className="toast-stack"><div className="toast"><Ic name="check" /><div><b>{toast.title}</b><span>{toast.msg}</span></div></div></div>}
      </div>
    </ErrorBoundary>
  );
}

function empInitials(name?: string) {
  return (name || "").split(" ").filter(Boolean).slice(0, 2).map((p) => p[0]).join("").toUpperCase() || "JE";
}

function Login({ onDone, flash }: { onDone: () => void; flash: (title: string, msg: string) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [rememberPassword, setRememberPassword] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(REMEMBER_LOGIN_KEY) || "null");
      if (saved?.username && saved?.password) { setUsername(saved.username); setPassword(saved.password); setRememberPassword(true); }
    } catch { localStorage.removeItem(REMEMBER_LOGIN_KEY); }
  }, []);

  const submit = async () => {
    if (busy) return;
    setBusy(true);
    try {
      // 10 Dec 2026 login lock: the server allows the app only on the employee's registered phone (this app id)
      await call(API.login, { email: username, password, device_id: getDeviceId() });
      if (rememberPassword) localStorage.setItem(REMEMBER_LOGIN_KEY, JSON.stringify({ username, password }));
      else localStorage.removeItem(REMEMBER_LOGIN_KEY);
      flash("Login successful", "Welcome to Jain Engineering Works HRMS");
      await onDone();
    } catch (error: any) {
      flash("Login failed", cleanErrorMessage(error) || "Invalid credentials");
    } finally { setBusy(false); }
  };

  const onKey = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Enter" && !busy) { event.preventDefault(); void submit(); }
  };

  return (
    <div className="shell">
      <div className="login-wrap" onKeyDown={onKey}>
        <div className="login-mark"><BrandMark /></div>
        <p className="eyebrow" style={{ textAlign: "center" }}>JEWIPL Employee app</p>
        <h1 className="h1" style={{ textAlign: "center" }}>Welcome <span className="g">back</span></h1>
        <p className="sub" style={{ textAlign: "center" }}>Sign in to mark attendance and manage your leave.</p>
        <LangPicker compact />
        <div className="field">
          <label>Employee ID or email</label>
          <div className="inp"><Ic name="user" /><input value={username} onChange={(e) => setUsername(e.target.value)} type="text" name="usr" inputMode="email" autoCapitalize="none" autoCorrect="off" spellCheck={false} autoComplete="username" placeholder="EMP-00148 or email" /></div>
        </div>
        <div className="field">
          <label>Password</label>
          <div className="inp">
            <input value={password} onChange={(e) => setPassword(e.target.value)} type={showPassword ? "text" : "password"} name="pwd" autoCapitalize="none" autoCorrect="off" spellCheck={false} autoComplete="current-password" placeholder="••••••••" />
            <button type="button" className="pwtoggle" onClick={() => setShowPassword((v) => !v)} aria-label={showPassword ? "Hide password" : "Show password"}><Ic name={showPassword ? "eyeoff" : "eye"} /></button>
          </div>
        </div>
        <label style={{ display: "flex", alignItems: "center", gap: 8, margin: "12px 2px 0", color: "var(--muted)", fontSize: 13, fontWeight: 600 }}>
          <input type="checkbox" style={{ width: 16, height: 16, accentColor: "var(--iris)" }} checked={rememberPassword} onChange={(e) => { const c = e.target.checked; setRememberPassword(c); if (!c) localStorage.removeItem(REMEMBER_LOGIN_KEY); }} />
          <span>Keep me signed in</span>
        </label>
        <div style={{ marginTop: 18 }}><button className="btn" type="button" disabled={busy} onClick={() => void submit()}><Ic name="check" /> {busy ? "Signing in…" : "Sign in"}</button></div>
        <div style={{ marginTop: 22, textAlign: "center", color: "var(--faint)", fontSize: 10.5 }}>Powered by <b style={{ color: "var(--muted)" }}>DUX Digitech</b></div>
      </div>
    </div>
  );
}

// Under "Loading JEW HRMS…" when it takes long, so nobody closes the app thinking it hangs
function SlowHint() {
  const [show, setShow] = useState(false);
  useEffect(() => { const timer = window.setTimeout(() => setShow(true), 8000); return () => window.clearTimeout(timer); }, []);
  return show ? <p className="sub" style={{ marginTop: 12, fontWeight: 400 }}>Slow internet, please wait. Do not close the app.</p> : null;
}

// Shown instead of the login page when the server does not answer while the app opens. Tries again every 5 seconds by itself.
function SlowNetwork({ retry, signIn }: { retry: () => Promise<void>; signIn: () => void }) {
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const go = async () => {
    if (running.current) return;
    running.current = true; setBusy(true);
    try { await retry(); } finally { running.current = false; setBusy(false); }
  };
  useEffect(() => {
    const timer = window.setInterval(() => void go(), 5000);
    const online = () => void go();
    window.addEventListener("online", online);
    return () => { window.clearInterval(timer); window.removeEventListener("online", online); };
  }, []);
  return <div className="shell center">
    <div className="empty" style={{ maxWidth: 320 }}>
      <h3>Slow internet</h3>
      <p>You are still signed in. The app is connecting again by itself.</p>
      <div style={{ marginTop: 16 }}><button className="btn" type="button" disabled={busy} onClick={() => void go()}><Ic name="refresh" className={busy ? "ic spin" : "ic"} /> {busy ? "Connecting…" : "Try now"}</button></div>
      <button type="button" onClick={signIn} style={{ marginTop: 16, background: "none", border: 0, color: "var(--muted)", fontSize: 12.5, textDecoration: "underline" }}>Sign in again</button>
    </div>
  </div>;
}

function NotPermitted() {
  return <div className="empty"><h3>Not permitted</h3><p>You do not have access to this screen.</p></div>;
}

function PullToRefresh({ children, onRefresh, refreshing }: { children: ReactNode; onRefresh: () => Promise<void>; refreshing: boolean }) {
  const startY = useRef(0);
  const pulling = useRef(false);
  const [distance, setDistance] = useState(0);
  const begin = (event: React.TouchEvent) => {
    if (window.scrollY > 2 || refreshing) return;
    startY.current = event.touches[0].clientY; pulling.current = true;
  };
  const move = (event: React.TouchEvent) => {
    if (!pulling.current) return;
    const delta = event.touches[0].clientY - startY.current;
    if (delta > 0) setDistance(Math.min(72, delta / 2));
  };
  const end = async () => {
    if (!pulling.current) return;
    const should = distance > 48; pulling.current = false; setDistance(0);
    if (should) await onRefresh();
  };
  return (
    <div className="ptr-wrap" onTouchStart={begin} onTouchMove={move} onTouchEnd={end} onTouchCancel={end}>
      <div className={`ptr-indicator ${refreshing || distance > 8 ? "show" : ""}`} style={{ transform: `translate(-50%, ${refreshing ? 10 : distance - 38}px)` }}>
        <Ic name="refresh" className={refreshing ? "ic spin" : "ic"} style={{ width: 16, height: 16 }} />
      </div>
      {children}
    </div>
  );
}

function MenuDrawer({ open, caps, active, session, openView, onClose, onLogout }: any) {
  const name = session?.employee?.employee_name || session?.user || "Employee";
  const emp = session?.employee?.employee || session?.employee?.name || "";
  const normal = [
    { view: "dashboard", label: "Dashboard", icon: "home" },
    caps.can_mark_attendance && { view: "attendance", label: "Mark attendance", icon: "fp" },
    caps.can_mark_attendance && { view: "history", label: "Attendance history", icon: "clock" },
    caps.can_apply_leave && { view: "leave", label: "Leave", icon: "leaf" },
    caps.can_apply_late_early && { view: "lateEarly", label: "Late / Early", icon: "clock" },
    caps.can_apply_on_duty && { view: "onDuty", label: "On Duty", icon: "briefcase" },
    caps.can_request_regularization && { view: "regularizationRequest", label: "Regularization", icon: "refresh" },
    caps.can_self_register_face && { view: "selfFace", label: "Register my face", icon: "camera" },
    { view: "notifications", label: "Notifications", icon: "bell" }
  ].filter(Boolean) as any[];
  const admin = [
    caps.can_view_admin && { view: "admin", label: "Admin panel", icon: "shield" },
    caps.can_approve_leave && { view: "leaveApproval", label: "Leave approval", icon: "check" },
    caps.can_approve_late_early && { view: "lateEarlyApproval", label: "Late/Early approval", icon: "check" },
    caps.can_approve_late_early_hr && { view: "lateEarlyApprovalHr", label: "Late/Early — HR approval", icon: "check" },
    caps.can_approve_on_duty && { view: "onDutyApproval", label: "On Duty approval", icon: "check" },
    caps.can_decide_cancellations && { view: "cancellationApproval", label: "Cancellations", icon: "close" },
    caps.can_view_admin && (caps.can_register_face || !caps.is_attendance_viewer) && { view: "employees", label: "Employees", icon: "users" },
    caps.can_view_admin && { view: "history", label: "Attendance calendar", icon: "calendar" },
    caps.is_attendance_viewer && { view: "staffRequests", label: "Staff requests", icon: "briefcase" },
    caps.can_view_my_decisions && { view: "myDecisions", label: "My decisions", icon: "check" },
    caps.can_cancel_team_leave && { view: "teamLeaves", label: "Staff leaves", icon: "leaf" },
    caps.can_view_approvers && { view: "approvers", label: "Approvers", icon: "check" },
    caps.can_register_face && { view: "face", label: "Face register", icon: "camera" },
    caps.can_approve_face && { view: "faceApproval", label: "Face approvals", icon: "check" },
    caps.can_approve_phone && { view: "phoneApproval", label: "Phone approvals", icon: "check" },
    caps.can_manage_locations && { view: "location", label: "Locations / geofence", icon: "pin" },
    caps.can_manage_leave_policy && { view: "leavePolicy", label: "Leave policy", icon: "leaf" },
    caps.can_manage_shift_policy && { view: "shiftPolicy", label: "Shift policy", icon: "clock" },
    caps.can_manage_regularization && { view: "regularization", label: "Regularization", icon: "refresh" }
  ].filter(Boolean) as any[];
  return (
    <>
      <div className={`scrim ${open ? "show" : ""}`} onClick={onClose} />
      <aside className={`drawer ${open ? "open" : ""}`}>
        <div className="drawer-head">
          <span className="avatar" style={{ width: 44, height: 44, borderRadius: 13, fontSize: 16 }}>{empInitials(name)}</span>
          <div><strong style={{ fontSize: 14, letterSpacing: "-.02em" }}>{name}</strong><div style={{ fontSize: 11, color: "var(--faint)" }}>{emp}</div></div>
        </div>
        {normal.map((item) => <button key={item.view} className={`dlink ${active === item.view ? "on" : ""}`} onClick={() => openView(item.view)}><Ic name={item.icon} /> {item.label}</button>)}
        {admin.length > 0 && <><div className="dsec">Admin</div>{admin.map((item) => <button key={item.view} className={`dlink ${active === item.view ? "on" : ""}`} onClick={() => openView(item.view)}><Ic name={item.icon} /> {item.label}</button>)}</>}
        <div className="dsec">Account</div>
        <button className={`dlink ${active === "profile" ? "on" : ""}`} onClick={() => openView("profile")}><Ic name="user" /> Profile</button>
        <button className={`dlink ${active === "settings" ? "on" : ""}`} onClick={() => openView("settings")}><Ic name="gear" /> Settings</button>
        <button className="dlink" onClick={onLogout}><Ic name="logout" /> Log out</button>
      </aside>
    </>
  );
}

/* ---------- shared presentational helpers ---------- */
function Stat({ icon, label, value, small, ink }: any) {
  return <div className="stat"><div className="lab">{icon && <Ic name={icon} />} {label}</div><div className={`val ${ink ? "ink" : ""}`}>{value}{small && <small>{small}</small>}</div></div>;
}
function Mod({ icon, cyan, title, sub, onClick }: any) {
  return <button className="mod" type="button" onClick={onClick}><span className={`mi ${cyan ? "cy" : ""}`}><Ic name={icon} /></span><span className="mt"><strong>{title}</strong><span>{sub}</span></span><span className="chev"><Ic name="chevron" /></span></button>;
}
function Chip({ kind = "info", icon, children }: any) {
  return <span className={`chip ${kind}`}>{icon && <Ic name={icon} />}{children}</span>;
}
// Who the request goes to (from capabilities.my_approvers), shown under each request form.
function ApproverHint({ text }: any) {
  if (!text) return null;
  return <div style={{ fontSize: 11.5, color: "var(--muted)", marginTop: 10 }}>Approval: <b style={{ color: "var(--iris)" }}>{text}</b></div>;
}
// "Pending with Bharat Jha (Department Head)" under a request that still waits for someone.
function PendingWith({ text }: any) {
  if (!text) return null;
  return <small style={{ display: "block", fontSize: 11, color: "var(--iris)", marginTop: 2, fontWeight: 600 }}>Pending with {text}</small>;
}
// HOD: leaves of his own staff (last month + upcoming), cancel the whole leave or some days of an approved one. The employee gets an e-mail.
function TeamLeaves({ flash }: any) {
  const [rows, setRows] = useState<any[] | null>(null);
  const [query, setQuery] = useState("");
  const [cancelFor, setCancelFor] = useState<any>(null);
  const [cf, setCf] = useState({ from_date: "", to_date: "", reason: "" });
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const load = async () => {
    try { const r = await call(API.getTeamLeaves, { days_back: 31 }); setRows(r.leaves || []); }
    catch (error: any) { setRows([]); flash("Staff leaves", cleanErrorMessage(error)); }
  };
  useEffect(() => { void load(); }, []);
  const ql = query.trim().toLowerCase();
  const shown = (rows || []).filter((l: any) => !ql || `${l.employee_name} ${l.employee} ${l.designation} ${l.project} ${l.leave_type}`.toLowerCase().includes(ql));
  const span = (a: string, b: string) => (a === b ? fmtDMY(a) : `${fmtDMY(a)} → ${fmtDMY(b)}`);
  const startCancel = (l: any) => { setCancelFor(l); setCf({ from_date: String(l.from_date), to_date: String(l.to_date), reason: "" }); };
  const doCancel = async () => {
    const l = cancelFor;
    if (!l) return;
    if (cf.reason.trim().length < 3) { flash("Reason required", "Please write why this leave is being cancelled."); return; }
    if (!cf.from_date || !cf.to_date || cf.from_date > cf.to_date) { flash("Invalid dates", "From date cannot be after To date."); return; }
    const partial = cf.from_date !== String(l.from_date) || cf.to_date !== String(l.to_date);
    if (!window.confirm(`Cancel ${l.employee_name}'s ${l.leave_type} for ${span(cf.from_date, cf.to_date)}?\n${l.employee_name} will get an e-mail about it.`)) return;
    const res: any = await runAction(`cancel-${l.name}`, async () => call(API.hodCancelLeave, { name: l.name, reason: cf.reason.trim(), ...(partial ? { from_date: cf.from_date, to_date: cf.to_date } : {}) }),
      { successTitle: "Leave cancelled", errorTitle: "Cancel failed" });
    if (res) { setCancelFor(null); await load(); }
  };
  return <>
    <div className="inp" style={{ marginBottom: 6 }}><Ic name="search" /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search name, post, project or leave type" /></div>
    <div className="sec-lab">Last 30 days & upcoming <span className="num" style={{ color: "var(--faint)" }}>{shown.length}</span></div>
    {rows === null ? <div className="empty"><p>Loading…</p></div> : shown.length ? shown.map((l: any) => {
      const approved = Boolean(l.approved);
      const open = cancelFor?.name === l.name;
      return <div className="card" key={l.name} style={{ marginBottom: 11 }}>
        <div style={{ display: "flex", alignItems: "flex-start", gap: 10, justifyContent: "space-between" }}>
          <div style={{ minWidth: 0 }}>
            <strong style={{ fontSize: 13.5 }}>{l.employee_name}</strong>
            <div style={{ fontSize: 11.5, color: "var(--faint)" }}>{[l.employee, l.designation, l.project].filter(Boolean).join(" · ")}</div>
            <div style={{ fontSize: 12.5, marginTop: 6 }}><b>{l.leave_type}</b>{l.half_day ? " · Half day" : ""} · {span(String(l.from_date), String(l.to_date))}{l.total_leave_days ? ` (${l.total_leave_days} d)` : ""}</div>
            {l.description ? <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 3 }}>Reason: {l.description}</div> : null}
            <PendingWith text={l.pending_with} />
          </div>
          <Chip kind={approved ? "ok" : "pend"}>{approved ? "Approved" : "Pending"}</Chip>
        </div>
        {open ? <div style={{ marginTop: 10 }}>
          {approved && !l.half_day && String(l.from_date) !== String(l.to_date) && <>
            <div style={{ fontSize: 11.5, color: "var(--muted)" }}>Cancel the whole leave, or change the dates to cancel only some days (the other days stay approved).</div>
            <div className="grid2" style={{ marginTop: 6 }}>
              <Field label="Cancel from" icon="calendar" type="date" value={cf.from_date} min={String(l.from_date)} max={String(l.to_date)} onChange={(v: string) => setCf({ ...cf, from_date: v })} />
              <Field label="Cancel to" icon="calendar" type="date" value={cf.to_date} min={cf.from_date || String(l.from_date)} max={String(l.to_date)} onChange={(v: string) => setCf({ ...cf, to_date: v })} />
            </div>
          </>}
          <Field label="Reason (required)" value={cf.reason} onChange={(v: string) => setCf({ ...cf, reason: v })} placeholder="Why is this leave cancelled? (sent to the employee)" />
          <div style={{ display: "flex", gap: 9, marginTop: 10 }}>
            <button className="btn ghost" type="button" disabled={isAnyBusy} onClick={() => setCancelFor(null)}>Back</button>
            <button className="btn danger" type="button" disabled={isAnyBusy || cf.reason.trim().length < 3} onClick={doCancel}>{isBusy(`cancel-${l.name}`) ? "Cancelling…" : "Cancel leave"}</button>
          </div>
        </div> : <button className="btn danger sm" style={{ width: "auto", padding: "0 14px", marginTop: 10 }} type="button" disabled={isAnyBusy} onClick={() => startCancel(l)}>Cancel leave</button>}
      </div>;
    }) : <div className="empty"><h3>No leave</h3><p>No pending or approved leave of your staff in this period.</p></div>}
  </>;
}
const DECISION_SECTIONS: [string, string][] = [["leave", "Leave"], ["attendance", "Attendance marked by you"], ["regularization", "Regularization"], ["late_early", "Late / Early"], ["on_duty", "On Duty"]];
// One month of what this approver decided (leave approved / rejected, attendance he marked, regularization, late-early, on duty).
// 16 Dec 2026: a supervisor with a view-only staff list sees his staff's Leave / On Duty / Regularization / Late-Early requests:
// what was asked, the reason, the status, whose approval it waits for and the approver's remark. No actions.
const STAFF_REQ_KINDS: [string, string][] = [["", "All"], ["leave", "Leave"], ["on_duty", "On Duty"], ["regularization", "Regularization"], ["late_early", "Late / Early"]];
const STAFF_REQ_STATES: [string, string][] = [["", "All"], ["pending", "Pending"], ["approved", "Approved"], ["rejected", "Rejected"], ["cancelled", "Cancelled"]];

function StaffRequests({ flash }: any) {
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [kind, setKind] = useState("");
  const [state, setState] = useState("");
  const [query, setQuery] = useState("");
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    call(API.getStaffRequests, { days: 60 })
      .then((r: any) => { if (!cancelled) setData(r); })
      .catch((error: any) => { if (!cancelled) { setData(null); flash("Staff requests", cleanErrorMessage(error)); } })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, []);
  const q = query.trim().toLowerCase();
  const all: any[] = data?.requests || [];
  const rows = all.filter((r: any) => (!kind || r.kind === kind) && (!state || r.state === state) && (!q || `${r.employee_name} ${r.employee} ${r.designation}`.toLowerCase().includes(q)));
  const counts = data?.counts || {};
  const chipRow = (items: [string, string][], cur: string, set: (v: string) => void) => (
    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
      {items.map(([k, l]) => <button key={k || "all"} type="button" className={`btn sm${cur === k ? "" : " ghost"}`} style={{ width: "auto", padding: "0 12px" }} onClick={() => set(k)}>{l}</button>)}
    </div>
  );
  return <>
    <div className="card">
      <div className="grid2" style={{ opacity: loading ? 0.55 : 1 }}>
        <Stat icon="clock" label="Pending" value={counts.pending || 0} />
        <Stat icon="check" label="Approved" value={counts.approved || 0} />
        <Stat icon="close" label="Rejected" value={counts.rejected || 0} />
        <Stat icon="users" label="Staff" value={data?.staff_count || 0} />
      </div>
      <div style={{ fontSize: 11.5, color: "var(--faint)", marginTop: 8 }}>Last 60 days + everything still pending. View only.</div>
    </div>
    <div className="inp mt"><Ic name="search" /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search name or post" /></div>
    {chipRow(STAFF_REQ_KINDS, kind, setKind)}
    {chipRow(STAFF_REQ_STATES, state, setState)}
    <div className="sec-lab">Requests <span className="num" style={{ color: "var(--faint)" }}>{rows.length}</span></div>
    {rows.length ? <div className="list card" style={{ padding: "4px 15px", opacity: loading ? 0.55 : 1 }}>
      {rows.map((r: any) => (
        <div className="row" key={`${r.kind}-${r.name}`} style={{ alignItems: "flex-start" }}>
          <div className="mid">
            <strong>{r.employee_name}</strong>
            <span>{r.designation ? `${r.designation} · ` : ""}<i style={{ fontStyle: "normal" }}>{r.type_label}</i></span>
            <small style={{ display: "block", fontSize: 12, marginTop: 3 }}>
              {r.sub ? <><i style={{ fontStyle: "normal" }}>{r.sub}</i>{" · "}</> : null}{r.from}{r.to ? ` – ${r.to}` : ""}{r.time ? ` · ${r.time}` : ""}{r.days ? <>{" · "}<i style={{ fontStyle: "normal" }}>{`${r.days} ${r.days === 1 ? "day" : "days"}`}</i></> : null}
            </small>
            {r.reason ? <small style={{ display: "block", fontSize: 11.5, color: "var(--muted)", marginTop: 2 }}>{`Reason: ${r.reason}`}</small> : null}
            {r.decision ? <small style={{ display: "block", fontSize: 11.5, color: "var(--muted)", marginTop: 2 }}>{`Decision: ${r.decision}`}</small> : null}
            {r.note ? <small style={{ display: "block", fontSize: 11.5, color: "var(--muted)", marginTop: 2 }}>{`Remark: ${r.note}`}</small> : null}
            {r.pending_with ? <small style={{ display: "block", fontSize: 11.5, color: "var(--pend)", marginTop: 2 }}>{`Waiting for: ${r.pending_with}`}</small> : null}
            <small style={{ display: "block", fontSize: 10.5, color: "var(--faint)", marginTop: 2 }}>{`Applied on: ${r.applied_on}`}</small>
          </div>
          <Chip kind={r.state === "approved" ? "ok" : r.state === "pending" ? "pend" : "err"}>{r.status}</Chip>
        </div>
      ))}
    </div> : <div className="empty"><h3>{loading ? "Loading…" : "No requests"}</h3><p>{loading ? "" : "No requests match."}</p></div>}
  </>;
}

function MyDecisions({ flash }: any) {
  const nowIst = istNow();
  const cur = `${nowIst.getFullYear()}-${String(nowIst.getMonth() + 1).padStart(2, "0")}`;
  const [month, setMonth] = useState(cur);
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    call(API.getMyDecisions, { month })
      .then((r: any) => { if (!cancelled) setData(r); })
      .catch((error: any) => { if (!cancelled) { setData(null); flash("My decisions", cleanErrorMessage(error)); } })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [month]);
  const [yy, mm] = month.split("-").map(Number);
  const shiftMonth = (delta: number) => {
    const t = yy * 12 + (mm - 1) + delta;
    const next = `${Math.floor(t / 12)}-${String((t % 12) + 1).padStart(2, "0")}`;
    if (next <= cur) setMonth(next);
  };
  const s = data?.summary || {};
  const tiles: [string, number][] = [
    ["Leave approved", s.leave_approved], ["Leave rejected", s.leave_rejected],
    ["Marked Present", s.marked_present], ["Marked Absent", s.marked_absent],
    ["Marked Half Day", s.marked_half_day], ["Regularization", (s.regularization_approved || 0) + (s.regularization_rejected || 0)],
    ["Late / Early", (s.late_early_approved || 0) + (s.late_early_rejected || 0)], ["On Duty", (s.on_duty_approved || 0) + (s.on_duty_rejected || 0)],
  ];
  return <>
    <div className="card">
      <div className="acal-nav">
        <button type="button" aria-label="Previous month" onClick={() => shiftMonth(-1)}>‹</button>
        <strong>{CAL_MONTHS[mm - 1]} {yy}</strong>
        <button type="button" aria-label="Next month" disabled={month >= cur} onClick={() => shiftMonth(1)}>›</button>
      </div>
      <div className="grid2" style={{ marginTop: 10, opacity: loading ? 0.55 : 1 }}>
        {tiles.map(([label, value]) => <Stat key={label} label={label} value={value || 0} />)}
      </div>
    </div>
    {DECISION_SECTIONS.map(([key, label]) => {
      const rows: any[] = data?.[key] || [];
      return <div key={key}>
        <div className="sec-lab">{label} <span className="num" style={{ color: "var(--faint)" }}>{rows.length}</span></div>
        {rows.length ? <div className="list card" style={{ padding: "4px 15px" }}>
          {rows.map((r: any, i: number) => (
            <div className="row" key={`${key}-${i}`} style={{ alignItems: "flex-start" }}>
              <div className="mid">
                <strong>{r.employee_name || r.employee}</strong>
                <span>{[r.designation, r.what].filter(Boolean).join(" · ")}</span>
                {r.note ? <small style={{ display: "block", fontSize: 11, color: "var(--muted)", marginTop: 2 }}>{r.note}</small> : null}
                <small style={{ display: "block", fontSize: 10.5, color: "var(--faint)", marginTop: 2 }}>{r.on}{r.stage ? ` · as ${r.stage}` : ""}</small>
              </div>
              <Chip kind={/reject|absent/i.test(String(r.action)) ? "err" : /half|late|early/i.test(String(r.action)) ? "pend" : "ok"}>{r.action}</Chip>
            </div>
          ))}
        </div> : <div style={{ fontSize: 12, color: "var(--faint)", padding: "0 4px 6px" }}>Nothing this month.</div>}
      </div>;
    })}
  </>;
}
function statusChipKind(status?: string) {
  const s = String(status || "").toLowerCase();
  if (s.includes("approv")) return "ok";
  if (s.includes("reject") || s.includes("cancel")) return "err";
  return "pend";
}

function Dashboard({ data, open, caps, flash, session, recheck }: any) {
  const emp = data?.employee || session?.employee || {};
  const t = data?.today || {};
  const status = data?.attendance_status || {};
  const name = emp.employee_name || "Employee";
  const guarded = (allowed: boolean, next: View, message: string) => { if (!allowed) { flash("Not configured", message); return; } open(next); };
  // 7 Dec 2026: the card only knew "in", so after Mark Out (status "completed") or an HR-resolved day ("regularized")
  // it said "Not marked / No check-in yet today" next to "Completed / 7h 4m"
  const dayDone = status.status === "completed", hrDone = status.status === "regularized";
  // 9 Dec 2026 shift duty (HR Rules Center): one shift is finished and the next one can still be marked in today
  const shiftDone = status.status === "shift_done";
  const checkedIn = !dayDone && !hrDone && !shiftDone && (status.status === "in" || t.status === "In");
  const inLabel = status.in_time_label || formatTime(status.in_time);
  const outLabel = status.out_time_label || formatTime(status.out_time);
  const leaveBal = (data?.leave_balance || []).reduce((a: number, b: any) => a + Number(b.unused_leaves || 0), 0);
  return <>
    <p className="eyebrow">Today overview</p>
    <h1 className="h1">{greeting()},<br /><span className="g">{name}</span></h1>
    <p className="sub"><span className="num">{fmtDMY(t.date || today())}</span> · {data?.shift || "General shift"}</p>

    {/* 29 Dec 2026: this used to be a silent home screen without Mark In */}
    {session && !session.employee && !caps.can_mark_attendance && !caps.can_view_admin && <div className="card" style={{ marginTop: 15 }}>
      <Chip kind="pend" icon="user">Login not linked</Chip>
      <p className="sub" style={{ marginTop: 9 }}>This login is not linked to an employee record, so Mark In is not shown. Please send this login ID to HR / IT:</p>
      <div className="mono" style={{ fontSize: 13, fontWeight: 600, wordBreak: "break-all" }}>{session.user}</div>
      <div style={{ marginTop: 12 }}><button className="btn" type="button" onClick={() => void recheck?.()}><Ic name="refresh" /> Check again</button></div>
    </div>}

    <div className="card accent" style={{ marginTop: 15, display: "flex", alignItems: "center", gap: 12 }}>
      <div style={{ flex: 1 }}>
        {dayDone ? <Chip kind="ok" icon="check">Completed</Chip> : hrDone ? <Chip kind="ok" icon="check">Regularized</Chip> : shiftDone ? <Chip kind="ok" icon="check">Shift done</Chip> : checkedIn ? <Chip kind="ok" icon="check">Checked in</Chip> : <Chip kind="pend" icon="clock">Not marked</Chip>}
        <div style={{ marginTop: 9, fontSize: 11.5, color: "var(--muted)" }}>{dayDone || shiftDone
          ? <>{inLabel ? <>In at <span className="num cy">{inLabel}</span><span> · </span></> : null}Out at <span className="num cy">{outLabel || "--:--"}</span></>
          : hrDone ? "Today’s attendance was already resolved by HR."
          : checkedIn && inLabel ? <>Since <span className="num cy">{inLabel}</span></> : "No check-in yet today"}</div>
      </div>
      <div style={{ textAlign: "right" }}>
        <div className="mono" style={{ fontSize: 22, fontWeight: 600, color: "var(--cyan)", letterSpacing: "-.02em" }}>{status.working_hours || (status.in_time && status.out_time ? formatWorkingHours(status.in_time, status.out_time) : "—")}</div>
        <div style={{ fontSize: 10, color: "var(--faint)", textTransform: "uppercase", letterSpacing: ".08em" }}>worked today</div>
      </div>
    </div>

    <div className="grid2" style={{ marginTop: 12 }}>
      <Stat icon="calendar" label="Status" value={<span style={{ fontSize: 17 }}>{t.status || "Not Marked"}</span>} />
      {data?.hide_leave_balance ? <Stat icon="calendar" label="Shift" value={<span style={{ fontSize: 17 }}>{data?.shift || "—"}</span>} /> : <Stat icon="leaf" label="Leave bal." value={leaveBal || 0} small=" days" />}
    </div>

    <div className="sec-lab">Quick actions</div>
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      {caps.can_mark_attendance && <Mod icon="fp" title="Mark attendance" sub="Face + geofence verified" onClick={() => guarded(caps.can_mark_attendance, "attendance", "Employee mapping is not configured. Please contact HR.")} />}
      <Mod icon="clock" cyan title="Attendance history" sub="Timeline & monthly summary" onClick={() => open("history")} />
      {caps.can_apply_leave && <Mod icon="leaf" title="Apply for leave" sub="Submit & track requests" onClick={() => guarded(caps.can_apply_leave, "leave", "Leave access is not configured. Please contact HR.")} />}
      {caps.can_apply_on_duty && <Mod icon="briefcase" title="On Duty" sub="Apply & track requests" onClick={() => guarded(caps.can_apply_on_duty, "onDuty", "On Duty access is not configured. Please contact HR.")} />}
      {caps.can_apply_late_early && <Mod icon="clock" cyan title="Late / Early request" sub="Apply for late coming or early going" onClick={() => guarded(caps.can_apply_late_early, "lateEarly", "Employee mapping is not configured. Please contact HR.")} />}
      {caps.can_request_regularization && <Mod icon="refresh" title="Regularization request" sub="Missed check-in/out? Request here" onClick={() => guarded(caps.can_request_regularization, "regularizationRequest", "Employee mapping is not configured. Please contact HR.")} />}
      <Mod icon="bell" cyan title="Notifications" sub="Alerts & reminders" onClick={() => open("notifications")} />
    </div>
  </>;
}

// 29 Dec 2026: "Location is off" was shown for three different problems. Say which one it is and what to do on the phone.
type LocationWhy = "denied" | "off" | "weak";
const LOCATION_HELP: Record<LocationWhy, { title: string; app: string[]; web: string[] }> = {
  denied: {
    title: "Location is not allowed for this app",
    app: ["Open the phone Settings, then Apps, JEW HRMS, Permissions, Location.", "Choose: Allow only while using the app. Turn on: Use precise location.", "Come back to this screen."],
    web: ["Tap the icon on the left of the web address, then Permissions, Location, Allow.", "Come back to this screen."]
  },
  off: {
    title: "Phone location is off",
    app: ["Swipe down from the top of the phone and turn on Location.", "Come back to this screen and wait 30 seconds."],
    web: ["Swipe down from the top of the phone and turn on Location.", "Come back to this screen and wait 30 seconds."]
  },
  weak: {
    title: "Location not found",
    app: ["Swipe down from the top of the phone and check that Location is on.", "Stand in the open, away from walls and roofs, and wait 30 seconds."],
    web: ["Swipe down from the top of the phone and check that Location is on.", "Stand in the open, away from walls and roofs, and wait 30 seconds."]
  }
};

function LocationHelp({ why, retry }: { why: LocationWhy; retry: () => void }) {
  const native = Boolean((window as any).Capacitor?.isNativePlatform?.());
  return <div className="card" style={{ margin: "10px auto 0", maxWidth: 340, textAlign: "left", padding: "12px 14px" }}>
    <b style={{ fontSize: 13 }}>What to do</b>
    <ol style={{ margin: "6px 0 0", paddingLeft: 20, fontSize: 12.5, lineHeight: 1.6 }}>
      {(native ? LOCATION_HELP[why].app : LOCATION_HELP[why].web).map((step) => <li key={step}>{step}</li>)}
    </ol>
    <button className="btn ghost" type="button" style={{ marginTop: 10, width: "100%" }} onClick={retry}><Ic name="refresh" /> <span>Try again</span></button>
  </div>;
}

function Attendance({ flash, onMarked, initialStatus, onCameraActiveChange, open, caps }: any) {
  const [status, setStatus] = useState<any>(initialStatus || null);
  const [verifyType, setVerifyType] = useState<"IN" | "OUT" | null>(null);
  // Live-scan sites only: ask the server for the random challenge as soon as the verify screen opens, so the tap does not wait for it.
  const challengeRef = useRef<{ c: any; t: number; type: string } | null>(null);
  useEffect(() => {
    if (!verifyType || !(isLiveScanSite() || status?.live_scan)) return;
    let alive = true;
    call(API.livenessStart, { type: verifyType }).then((c: any) => { if (alive && c?.enabled && !c.locked) challengeRef.current = { c, t: Date.now(), type: verifyType }; }).catch(() => { /* confirmVerify fetches its own */ });
    return () => { alive = false; };
  }, [verifyType]);
  const [coords, setCoords] = useState<GeolocationCoordinates | null>(null);
  const [gpsStatus, setGpsStatus] = useState("Captured on submit");
  const [cameraStatus, setCameraStatus] = useState("Starting camera...");
  const [faceStatus, setFaceStatus] = useState("Looking for face...");
  const [submitting, setSubmitting] = useState(false);
  const [nowText, setNowText] = useState("");
  const [cameraReady, setCameraReady] = useState(false);
  // 24 Dec 2026: back camera, only for the employees HR switched it on for (server flag status.back_camera); everybody else: front camera
  const [backCam, setBackCam] = useState(true);
  const useBackCam = Boolean(status?.back_camera) && backCam;
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const autoSubmitRef = useRef(false);
  // Speed: GPS fix started before the user taps Mark In/Out, and stage timings sent with the punch (stored in Punch audit).
  const prewarmRef = useRef<{ p: Promise<GeolocationCoordinates>; at: number } | null>(null);
  const tapRef = useRef(0); const camMsRef = useRef(0); const triesRef = useRef(0);
  // smart-blink trial: one automatic re-scan per tap, run through the latest confirmVerify (fresh state)
  const autoRetryRef = useRef(0); const confirmRef = useRef<(() => Promise<void>) | null>(null);

  useEffect(() => { setStatus(initialStatus || null); }, [initialStatus]);
  useEffect(() => {
    if (!status) call(API.getTodayAttendanceStatus).then(setStatus).catch((error) => flash("Unable to load", cleanErrorMessage(error)));
  }, []);
  useEffect(() => {
    const tick = () => setNowText(new Date().toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit" }));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, []);

  // GPS: the first fix a phone hands back is often a coarse Wi-Fi / mobile-tower estimate (hundreds of metres to a few km
  // off) or a cached one - that is why one or two people standing at the site got "outside geofence" while the person
  // next to them passed. So: high accuracy, no cached fix, keep listening for up to GPS_WAIT_MS and keep the most
  // accurate fix, stopping early once it is GOOD_ACC_M or better. Coarse network location is used only when GPS gives nothing.
  const GOOD_ACC_M = 50, OK_ACC_M = 100, GPS_WAIT_MS = 12000;
  const bestFix = (highAccuracy: boolean, waitMs: number) => new Promise<GeolocationCoordinates>((resolve, reject) => {
    let best: GeolocationCoordinates | null = null, done = false, watchId = -1, lastCode = 3;
    const finish = (err?: any) => {
      if (done) return;
      done = true; window.clearTimeout(timer);
      try { navigator.geolocation.clearWatch(watchId); } catch { /* ignore */ }
      if (best) resolve(best); else reject(err || { code: lastCode });
    };
    const timer = window.setTimeout(() => finish(), waitMs);
    watchId = navigator.geolocation.watchPosition((pos) => {
      if (!best || pos.coords.accuracy < best.accuracy) best = pos.coords;
      if (pos.coords.accuracy <= GOOD_ACC_M) finish();
    }, (err) => { if (err?.code) lastCode = err.code; if (err && err.code === 1) finish(err); /* timeout / unavailable: keep listening until waitMs */ },
    { enableHighAccuracy: highAccuracy, timeout: waitMs, maximumAge: 0 });
  });
  const getCurrentLocation = async (): Promise<GeolocationCoordinates> => {
    if (!navigator.geolocation) throw new Error("Location is not available on this device.");
    try { return await bestFix(true, GPS_WAIT_MS); }
    catch (err: any) {
      const notAllowed = () => Object.assign(new Error("Location is turned off for this app. Please enable location/GPS and allow access, then try again."), { why: "denied" });
      if (err && err.code === 1) throw notAllowed();
      try { return await bestFix(false, 15000); }
      catch (err2: any) {
        if (err2?.code === 1) throw notAllowed();
        throw Object.assign(new Error("Could not get your location. Please turn on GPS/location and try again in an open area."), { why: err2?.code === 2 || err?.code === 2 ? "off" : "weak" });
      }
    }
  };
  // The GPS fix is the slowest part on a cold phone, so it starts as soon as Mark In / Mark Out is possible (screen opened) and the
  // punch re-uses it while it is fresh - unless that early fix was weak, then a new one is taken and the better of the two is used.
  const prewarmFresh = () => { const pre = prewarmRef.current; return pre && Date.now() - pre.at < 45000 ? pre : null; };
  const startLocation = (): Promise<GeolocationCoordinates> => {
    const pre = prewarmFresh();
    if (!pre) return getCurrentLocation();
    return pre.p.then((c) => (c.accuracy <= OK_ACC_M ? c : getCurrentLocation().then((n) => (n.accuracy < c.accuracy ? n : c)).catch(() => c)))
      .catch(() => getCurrentLocation());
  };
  useEffect(() => {
    if (verifyType || !navigator.geolocation) return;
    if (!status?.can_mark_in && !status?.can_mark_out) return;
    const pre = prewarmRef.current;
    if (pre && Date.now() - pre.at < 20000) return;
    const p = getCurrentLocation(); p.catch(() => { /* retried when the punch starts */ });
    prewarmRef.current = { p, at: Date.now() };
  }, [status?.can_mark_in, status?.can_mark_out, verifyType]);

  const stopVerifyCamera = () => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
    setCameraReady(false);
    onCameraActiveChange?.(false);
  };
  // Each punch attempt gets a run number. Closing the verify screen or starting a new attempt moves it on, so an older
  // attempt that is still waiting for GPS is dropped instead of being sent alongside the new one (that sent two
  // Mark In requests together and saved two IN punches for the same day).
  const runRef = useRef(0);
  const closeVerify = () => {
    runRef.current += 1;
    stopVerifyCamera(); autoSubmitRef.current = false; triesRef.current = 0; setVerifyType(null); setSubmitting(false);
    setCoords(null); setGpsStatus("Captured on submit"); setCameraStatus("Starting camera..."); setFaceStatus("Looking for face...");
  };
  useEffect(() => {
    const close = () => closeVerify();
    window.addEventListener("jew-hrms-close-attendance-verify", close);
    return () => { window.removeEventListener("jew-hrms-close-attendance-verify", close); stopVerifyCamera(); };
  }, []);

  const startVerifyCamera = async () => {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("Camera is not available on this device.");
    setCameraStatus("Starting camera..."); setFaceStatus("Looking for face...");
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: useBackCam ? "environment" : "user", width: { ideal: 720 }, height: { ideal: 720 } }, audio: false });
    streamRef.current = stream; onCameraActiveChange?.(true);
    const video = videoRef.current; const canvas = canvasRef.current;
    if (!video || !canvas) throw new Error("Camera is not ready.");
    video.srcObject = stream; video.muted = true; video.playsInline = true;
    await new Promise<void>((resolve) => { if (video.readyState >= 2) return resolve(); video.onloadedmetadata = () => resolve(); });
    await video.play();
    for (let i = 0; i < 20; i += 1) { if (video.videoWidth > 0 && video.videoHeight > 0) break; await new Promise((resolve) => window.setTimeout(resolve, 100)); }
    if (!video.videoWidth || !video.videoHeight) throw new Error("Camera is still starting. Please try again.");
    setCameraReady(true); setCameraStatus("Camera ready"); setFaceStatus("Ready to capture");
    camMsRef.current = Math.round(performance.now() - tapRef.current);
  };

  useEffect(() => {
    if (!verifyType) return;
    let cancelled = false;
    autoSubmitRef.current = false;
    stopVerifyCamera(); setCoords(null); setGpsStatus("Captured on submit");
    startVerifyCamera().catch((error) => {
      if (!cancelled) { setCameraStatus("Camera unavailable"); setFaceStatus("Camera permission required"); flash("Camera failed", cleanErrorMessage(error)); }
    });
    return () => { cancelled = true; };
  }, [verifyType]);

  useEffect(() => {
    if (verifyType && cameraReady && !submitting && !autoSubmitRef.current) { autoSubmitRef.current = true; void confirmVerify(); }
  }, [verifyType, cameraReady]);

  const captureCurrentFrame = () => {
    const video = videoRef.current;
    if (!video || !streamRef.current || !video.videoWidth || !video.videoHeight) throw new Error("Camera is still starting. Please try again.");
    const frame = regGrabFrame(video, 560, 0.85);
    if (!frame) throw new Error("Camera is still starting. Please try again.");
    return frame;
  };
  const openVerify = (type: "IN" | "OUT") => {
    if (type === "IN" && !status?.can_mark_in) { flash("Attendance", !faceReady ? "Face not registered. Please contact admin." : !locationReady ? (status?.location_help || "Location not assigned. Please contact admin.") : "Mark In is not available now."); return; }
    if (type === "OUT" && !status?.can_mark_out) { flash("Attendance", !faceReady ? "Face not registered. Please contact admin." : !locationReady ? (status?.location_help || "Location not assigned. Please contact admin.") : "Mark Out is not available now."); return; }
    tapRef.current = performance.now(); camMsRef.current = 0; triesRef.current = 0; autoRetryRef.current = 0;
    setVerifyType(type);
  };
  const runActiveLiveness = async (challenge: any): Promise<any[]> => {
    const getV = () => (streamRef.current ? videoRef.current : null);
    let frames: any[] | null = null;
    // 10 Dec 2026: guided_required (attendance) - a printed photo passed through the plain film scan, so it is never used then
    const must = Boolean(challenge.guided_required);
    if (challenge.guided) {
      // MediaPipe watches the face live; if it cannot run on this phone the timed scan below takes over (not when guided_required)
      try { frames = await guidedLiveScan(getV, challenge.steps || [], setFaceStatus, 480, false, { cues: challenge.blink_cues, windowMs: challenge.blink_window_ms }, must ? 25000 : 12000); }
      catch (error) { if (!getV() || must) throw error; frames = null; }
    }
    if (!frames && must) throw new Error(FACE_CHECK_LOADING);
    if (!frames) frames = await liveFilmScan(getV, challenge.steps || [], setFaceStatus, 480);
    setFaceStatus("Verifying live scan...");
    return frames;
  };
  const runActiveLivenessSmart = async (challenge: any): Promise<any[]> => {
    // smart-blink trial: same as above, with the guided scan in smart mode
    const getV = () => (streamRef.current ? videoRef.current : null);
    let frames: any[] | null = null;
    const must = Boolean(challenge.guided_required);
    if (challenge.guided) {
      try { frames = await guidedLiveScan(getV, challenge.steps || [], setFaceStatus, 480, true, { cues: challenge.blink_cues, windowMs: challenge.blink_window_ms }, must ? 25000 : 12000); }
      catch (error) { if (!getV() || must || cleanErrorMessage(error) === SMART_NO_FACE) throw error; frames = null; }
    }
    if (!frames && must) throw new Error(FACE_CHECK_LOADING);
    if (!frames) frames = await liveFilmScan(getV, challenge.steps || [], setFaceStatus, 480);
    setFaceStatus("Verifying live scan...");
    return frames;
  };
  // people with the live check: load MediaPipe in the background as soon as this screen opens (first time ~18 MB, then cached)
  useEffect(() => { if (isLiveScanSite() || status?.live_scan) void loadFaceLandmarker().catch(() => undefined); }, [status?.live_scan]);
  const confirmVerify = async () => {
    if (!verifyType || submitting) return;
    setSubmitting(true);
    const myRun = ++runRef.current;
    const cancelled = () => runRef.current !== myRun;
    // GPS runs in parallel with the photo (or was already pre-warmed) on every site - the punch never waits for it afterwards.
    // the whole site, or this employee's own live-check switch (status.live_scan from the server)
    const liveOn = isLiveScanSite() || Boolean(status?.live_scan);
    // 7 Dec 2026 smart-blink trial - only for employees the server lists (status.live_scan_smart)
    const smartRun = Boolean(status?.live_scan_smart);
    let retryAfter = false;
    triesRef.current += 1;
    const tConfirm = performance.now();
    const usedPre = Boolean(prewarmFresh());
    const locPromise = startLocation();
    locPromise.catch(() => { /* surfaced where it is awaited */ });
    try {
      // Ask the server whether this site needs the active live scan. Any failure here (or "enabled: false")
      // simply keeps the normal single-selfie flow below - the server still enforces its own rules.
      let challenge: any = null;
      if (liveOn) {
        const pre = challengeRef.current; challengeRef.current = null;
        // smart: the server gives these challenges 180 s, so a prefetched one stays usable for 2 minutes
        const reuseMs = smartRun && Number(pre?.c?.ttl || 0) >= 180 ? 120000 : 40000;
        if (pre && pre.type === verifyType && Date.now() - pre.t < reuseMs) challenge = pre.c;
        else if (smartRun) {
          // smart: on a slow network do not fall back to a plain selfie (the server rejects it as "live scan required") -
          // ask twice, else stop here with a clear message
          for (let i = 0; i < 2 && !challenge; i += 1) {
            try { challenge = await call(API.livenessStart, { type: verifyType }); } catch { challenge = null; if (i === 0) await regSleepMs(1200); }
            if (cancelled()) return;
          }
          if (!challenge) throw new Error(SMART_SLOW_NET);
        }
        else { try { challenge = await call(API.livenessStart, { type: verifyType }); } catch { challenge = null; } }
      }
      let liveFrames: any[] | null = null;
      if (challenge?.enabled) {
        if (challenge.locked) throw new Error(challenge.message || "Too many failed attempts. Please try again later.");
        liveFrames = await (smartRun && challenge.smart ? runActiveLivenessSmart(challenge) : runActiveLiveness(challenge));
        // screen colour check (only when the server asked for it): the screen glows the server's random colours
        if (liveFrames && Array.isArray(challenge.flash) && challenge.flash.length) liveFrames = [...liveFrames, ...(await flashScan(() => (streamRef.current ? videoRef.current : null), challenge.flash))];
      }
      setFaceStatus("Face captured");
      const tCap = performance.now();
      const capturedImage = liveFrames ? (typeof liveFrames[0] === "string" ? liveFrames[0] : liveFrames[0]?.f) : captureCurrentFrame();
      const capMs = Math.round(performance.now() - tCap);
      if (!capturedImage) { flash("Face required", "Please keep your full face inside the frame."); return; }
      setGpsStatus("Capturing GPS...");
      const tGps = performance.now();
      // Employees HR marked "location not required": GPS is only tried briefly (best effort); no fix / GPS off never blocks the punch.
      const optionalLoc = Boolean(status?.location_optional);
      const currentCoords: GeolocationCoordinates | null = optionalLoc
        ? await Promise.race([locPromise.catch(() => null), new Promise<null>((r) => window.setTimeout(() => r(null), 3000))])
        : await locPromise;
      if (cancelled()) return;   // screen closed or a newer attempt started while waiting for GPS - never send this one
      const gpsMs = Math.round(performance.now() - tGps);
      if (currentCoords) setCoords(currentCoords);
      setGpsStatus(currentCoords ? "Captured" : "Skipped"); setFaceStatus("Verifying face");
      const firstTry = triesRef.current === 1;
      const clientTimings = JSON.stringify({ v: 1, try: triesRef.current, cam: firstTry ? camMsRef.current : 0, cap: capMs, gps: gpsMs, pw: usedPre ? 1 : 0, lead: Math.round(performance.now() - (firstTry ? tapRef.current : tConfirm)) });
      const sendOnce = (c: GeolocationCoordinates | null) => call(API.markAttendance, { type: verifyType, face_image: capturedImage, latitude: c?.latitude, longitude: c?.longitude, accuracy: c?.accuracy, timestamp: new Date().toISOString(), device_id: getDeviceId(), client_timings: clientTimings, ...(liveFrames ? { liveness_challenge: challenge.token, liveness_frames: liveFrames } : {}) });
      // 29 Dec 2026: the connection broke while the punch was being sent - send the same punch once more. It cannot be doubled:
      // the server refuses a second Mark In / Mark Out, and the check in the catch below then shows it as done.
      const send = async (c: GeolocationCoordinates | null) => {
        try { return await sendOnce(c); }
        catch (err) {
          if (!isNetError(err) || cancelled()) throw err;
          setFaceStatus("Internet is slow - sending again");
          await regSleepMs(2500);
          if (cancelled()) throw err;
          return sendOnce(c);
        }
      };
      let result: any;
      try { result = await send(currentCoords); }
      catch (err: any) {
        // "Outside geofence" on a weak fix: take one fresh, longer GPS fix and send the same photo again before giving up.
        const outside = /geofence|outside .*location/i.test(String(err?.message || ""));
        if (!outside || optionalLoc || !currentCoords || currentCoords.accuracy <= GOOD_ACC_M) throw err;
        setGpsStatus("Improving GPS...");
        const better = liveFrames ? null : await bestFix(true, 15000).catch(() => null);
        if (cancelled()) return;
        if (better && better.accuracy < currentCoords.accuracy) {
          setCoords(better);
          try { result = await send(better); }
          catch (err2: any) {
            if (/geofence|outside .*location/i.test(String(err2?.message || "")) && better.accuracy > OK_ACC_M) throw new Error("Outside assigned geofence. Your GPS signal is weak (about " + Math.round(better.accuracy) + " m). Step into an open area, wait a few seconds and try again.");
            throw err2;
          }
        } else if (currentCoords.accuracy > OK_ACC_M) {
          throw new Error("Outside assigned geofence. Your GPS signal is weak (about " + Math.round(currentCoords.accuracy) + " m). Step into an open area, wait a few seconds and try again.");
        } else throw err;
      }
      // The punch is saved server-side at this point: a hiccup refreshing the dashboard
      // must not leave the user stuck on the verify screen.
      if (result?.attendance_status) setStatus(result.attendance_status);
      // The punch is saved - close at once and refresh the dashboard in the background (status is already set above).
      flash("Attendance", result.message || toastText(result.code));
      closeVerify();
      void Promise.resolve(onMarked?.()).catch(() => { /* non-fatal - status refreshes when the tab reopens */ });
      reloadAfterPunch();
    } catch (error) {
      setFaceStatus(cleanErrorMessage(error));
      // The server may have recorded the punch before the error came back (e.g. a step
      // after the check-in failed). Resync, so the screen reflects reality instead of
      // offering the same Mark In / Mark Out again.
      let done = false;
      let doneMsg = verifyType === "OUT" ? "Mark Out recorded." : "Mark In recorded.";
      try {
        const fresh: any = await call(API.getTodayAttendanceStatus);
        setStatus(fresh);
        // Leave the verify screen (and never offer the same Mark In / Mark Out
        // again) once today is settled - already punched, fully completed, or
        // HR-resolved. Only a genuinely still-open action stays for a retry.
        if (verifyType === "OUT") {
          done = fresh?.status === "completed" || fresh?.status === "regularized" || fresh?.status === "shift_done";
        } else {
          done = fresh?.status === "in" || fresh?.status === "completed" || fresh?.status === "regularized";
        }
        if (fresh?.status === "completed") doneMsg = "Attendance already completed for today.";
        else if (fresh?.status === "regularized") doneMsg = "Today’s attendance was already resolved by HR.";
      } catch {
        // Could not refresh (offline). Fall back to the error text: an "already
        // marked / completed / resolved" error still means the day is settled.
        const m = cleanErrorMessage(error).toLowerCase();
        done = m.includes("already") && (m.includes("complet") || m.includes("marked") || m.includes("resolved"));
        doneMsg = cleanErrorMessage(error);
      }
      if (done) {
        try { await onMarked?.(); } catch { /* non-fatal */ }
        flash("Attendance", doneMsg);
        closeVerify();
        reloadAfterPunch();
      } else if (smartRun && autoRetryRef.current < 1 && SMART_RETRY_RE.test(cleanErrorMessage(error))) {
        // smart trial: the server missed the blink / lost the face - run ONE fresh scan by itself instead of showing a failure
        autoRetryRef.current += 1;
        retryAfter = true;
        setFaceStatus(SMART_RETRY);
      } else {
        flash("Attendance failed", cleanErrorMessage(error));
      }
    } finally { if (!cancelled()) setSubmitting(false); }   // a dropped attempt must not unlock the newer one's button
    if (retryAfter && !cancelled()) window.setTimeout(() => { if (!cancelled()) void confirmRef.current?.(); }, 1200);
  };
  confirmRef.current = confirmVerify;

  const faceReady = status?.face_registered ?? status?.face_status?.registered ?? true;
  const locationReady = status?.location_assigned ?? ((status?.location_details?.assigned || status?.location_status?.assigned || 0) > 0);
  const nextType: "IN" | "OUT" = status?.status === "in" ? "OUT" : "IN";
  const canUseAction = nextType === "IN" ? Boolean(status?.can_mark_in) : Boolean(status?.can_mark_out);
  const inLabel = status?.in_time_label || formatTime(status?.in_time);
  const outLabel = status?.out_time_label || formatTime(status?.out_time);
  const completed = status?.status === "completed";
  const shiftDone = status?.status === "shift_done";   // shift duty: a shift is finished, the next one can be marked in
  const shownDone = completed || shiftDone;

  // 12 Dec 2026: "Geofence / Range / You" card instead of the old "Geofence OK" chip (which only meant "a site is assigned").
  // Read-only: the phone's GPS point is checked with the same server rule as the punch; the punch itself is unchanged.
  // Shown ALWAYS (user's wish): live GPS while the day is open ("live"), today's last punch once it is done ("done"),
  // plain "Not assigned" / "Not required" otherwise.
  const geoMode: "none" | "optional" | "done" | "live" = status?.location_optional ? "optional" : !locationReady ? "none"
    : (completed || status?.status === "regularized") ? "done" : "live";
  const geoActive = geoMode === "live";
  const [lastPlace, setLastPlace] = useState<any>(null);
  useEffect(() => {
    if (geoMode !== "done") return;
    let stop = false;
    call<any>(API.myLastPunchPlace).then((r) => { if (!stop) setLastPlace(r?.found ? r : { found: false }); }).catch(() => undefined);
    return () => { stop = true; };
  }, [geoMode, status?.out_time]);
  const [geoInfo, setGeoInfo] = useState<{ state: "loading" | "off" | "ok"; why?: LocationWhy; site?: string; radius?: number; distance?: number; inside?: boolean }>({ state: "loading" });
  const geoRunRef = useRef<(() => Promise<void>) | null>(null);
  useEffect(() => {
    if (verifyType || !geoActive || !navigator.geolocation) return;
    let stop = false;
    const run = async () => {
      let c: GeolocationCoordinates;
      try {
        const pre = prewarmRef.current;
        const fresh = pre && Date.now() - pre.at < 20000 ? pre.p : null;
        const p = fresh || getCurrentLocation();
        if (!fresh) { p.catch(() => undefined); prewarmRef.current = { p, at: Date.now() }; }
        c = await p;
      } catch (error: any) {
        if (!stop) setGeoInfo({ state: "off", why: error?.why || "weak" });
        return;
      }
      try {
        const r = await call<any>(API.checkMyGeofence, { latitude: c.latitude, longitude: c.longitude, accuracy: c.accuracy });
        if (!stop && r && !r.optional) setGeoInfo({ state: "ok", site: r.site, radius: Number(r.radius) || 0, distance: Number(r.distance) || 0, inside: Boolean(r.inside) });
      } catch { /* card keeps its last value; the punch still checks on the server */ }
    };
    void run();
    geoRunRef.current = async () => { prewarmRef.current = null; setGeoInfo({ state: "loading" }); await run(); };
    const t = window.setInterval(() => { if (document.visibilityState === "visible") void run(); }, 20000);
    // back from the phone's Settings: look again at once (a short pause is only the permission question itself)
    let hiddenAt = 0;
    const back = () => {
      if (document.visibilityState !== "visible") { hiddenAt = Date.now(); return; }
      if (hiddenAt && Date.now() - hiddenAt > 5000) { prewarmRef.current = null; void run(); }
    };
    document.addEventListener("visibilitychange", back);
    return () => { stop = true; geoRunRef.current = null; window.clearInterval(t); document.removeEventListener("visibilitychange", back); };
  }, [verifyType, geoActive]);

  if (verifyType) {
    return (
      <div style={{ textAlign: "center" }}>
        <p className="eyebrow">Attendance verify</p>
        <h1 className="h1">Verify &amp; <span className="g">mark {verifyType === "IN" ? "in" : "out"}</span></h1>
        <div className="facebox" style={{ marginTop: 18, height: 300 }}>
          <span className="brk b1" /><span className="brk b2" /><span className="brk b3" /><span className="brk b4" />
          <video ref={videoRef} autoPlay muted playsInline style={useBackCam ? { transform: "none" } : undefined} />
          <canvas ref={canvasRef} hidden />
          <div className="scan"><span className="chip ok"><Ic name="camera" /> {faceStatus}</span></div>
        </div>
        <p className="sub" style={{ marginTop: 12 }}>Center your face in the frame — verification &amp; submit are automatic.</p>
        {useBackCam && <p className="sub" style={{ marginTop: 6, fontWeight: 600 }}>Back camera is on. Blink once when the phone vibrates.</p>}
        <p className="sub" style={{ marginTop: 6, fontSize: 11.5 }}>Your face photo, device and location are recorded to verify attendance.</p>
        <div style={{ marginTop: 12, display: "flex", gap: 9, justifyContent: "center", flexWrap: "wrap" }}>
          <Chip kind="info" icon="pin">{coords ? `${coords.latitude.toFixed(4)}, ${coords.longitude.toFixed(4)}` : gpsStatus}</Chip>
          <Chip kind="data" icon="clock">IST {nowText}</Chip>
        </div>
        <div style={{ marginTop: 16 }}>
          <button className="btn ok" type="button" disabled={!cameraReady || submitting} onClick={() => { autoSubmitRef.current = true; autoRetryRef.current = 0; void confirmVerify(); }}>
            <Ic name="check" /> {submitting ? "Verifying…" : !cameraReady ? "Starting camera…" : `Retry mark ${verifyType === "IN" ? "in" : "out"}`}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div style={{ textAlign: "center" }}>
      <div className="ring" style={{ background: shownDone ? "conic-gradient(var(--ok) 0deg 360deg)" : status?.status === "in" ? "conic-gradient(var(--iris) 0deg 246deg,var(--surface-3) 246deg 360deg)" : "conic-gradient(var(--surface-3) 0deg 360deg)" }}>
        <div className="in">
          <div className="k">{shownDone ? "Out at" : status?.status === "in" ? "In at" : "Today"}</div>
          <div className="v">{shownDone ? (outLabel || "--:--") : status?.status === "in" ? (inLabel || "--:--") : "--:--"}</div>
          <div className="s">{shownDone ? (status?.working_hours || formatWorkingHours(status?.in_time, status?.out_time)) : status?.status_label || "Not marked yet"}</div>
        </div>
      </div>
      <div className="facebox" style={{ marginTop: 18 }}>
        <span className="brk b1" /><span className="brk b2" /><span className="brk b3" /><span className="brk b4" />
        <Ic name="camera" />
      </div>
      <p className="sub" style={{ marginTop: 12 }}>{!faceReady ? (status?.face_status?.pending ? "Your face is waiting for approval." : caps?.can_self_register_face ? "Face not registered. Register your face below." : "Face not registered. Please contact admin.") : !locationReady ? (status?.location_help || "Location not assigned. Please contact admin.") : "Center your face in the frame — verification is automatic."}</p>
      {faceReady && locationReady && <p className="sub" style={{ marginTop: 4, fontSize: 11.5 }}>Your face photo, device and location are recorded to verify attendance.</p>}
      {!faceReady && caps?.can_self_register_face && <div style={{ marginTop: 12 }}><button className="btn" type="button" onClick={() => open?.("selfFace")}><Ic name="camera" /> {status?.face_status?.pending ? "Send a new face photo" : "Register my face"}</button></div>}
      {!completed && <div style={{ marginTop: 16 }}>
        {shiftDone && <p className="sub" style={{ marginBottom: 10 }}>{status?.status_label}</p>}
        {Boolean(status?.back_camera) && <div role="group" style={{ display: "flex", gap: 9, marginBottom: 12 }}>
          {[false, true].map((back) => <button key={String(back)} className="btn ghost" type="button" aria-pressed={backCam === back} onClick={() => setBackCam(back)}
            style={{ flex: 1, ...(backCam === back ? { borderColor: "var(--iris)", boxShadow: "inset 0 0 0 1px var(--iris)" } : { color: "var(--muted)" }) }}>{back ? "Back camera" : "Front camera"}</button>)}
        </div>}
        <button className={`btn ${nextType === "IN" ? "ok" : ""}`} type="button" disabled={!canUseAction} onClick={() => openVerify(nextType)}><Ic name="check" /> Verify &amp; mark {nextType === "IN" ? "in" : "out"}</button>
      </div>}
      {completed && <div style={{ marginTop: 14 }}><Chip kind="ok" icon="check">Attendance completed</Chip></div>}
      <div style={{ margin: "12px auto 0", maxWidth: 340, textAlign: "left", fontSize: 13, lineHeight: 1.75, padding: "10px 14px", borderRadius: 12, background: "var(--surface)", border: "1px solid var(--hair)" }}>
        <div><span style={{ color: "var(--muted)" }}>Geofence:</span>{" "}
          <b>{geoMode === "optional" ? "Not required" : geoMode === "none" ? "Not assigned"
            : geoMode === "done" ? (lastPlace?.site || "—") : (geoInfo.state === "ok" && geoInfo.site ? geoInfo.site : "—")}</b>
        </div>
        <div><span style={{ color: "var(--muted)" }}>Range:</span>{" "}
          <b>{geoMode === "done" ? (lastPlace?.radius ? `${Math.round(lastPlace.radius)} m` : "—")
            : geoMode === "live" && geoInfo.state === "ok" && geoInfo.radius ? `${Math.round(geoInfo.radius)} m` : "—"}</b>
        </div>
        <div><span style={{ color: "var(--muted)" }}>You:</span>{" "}
          {geoMode === "optional" || geoMode === "none" ? <b>—</b>
            : geoMode === "done" ? (lastPlace?.found
              ? <><b>{`${Math.round(lastPlace.distance || 0)} m from site`}</b> · <b style={{ color: lastPlace.inside ? "var(--ok)" : "var(--err)" }}>{lastPlace.inside ? "Inside" : "Outside"}</b> <span style={{ color: "var(--muted)" }}>{`(${lastPlace.log_type} ${lastPlace.time})`}</span></>
              : <b>—</b>)
            : geoInfo.state === "loading" ? <b>Getting your location…</b>
            : geoInfo.state === "off" ? <b style={{ color: "var(--err)" }}>{LOCATION_HELP[geoInfo.why || "weak"].title}</b>
            : <><b>{`${Math.round(geoInfo.distance || 0)} m from site`}</b> · <b style={{ color: geoInfo.inside ? "var(--ok)" : "var(--err)" }}>{geoInfo.inside ? "Inside" : `Outside, move ${Math.max(1, Math.ceil((geoInfo.distance || 0) - (geoInfo.radius || 0)))} m closer`}</b></>}
        </div>
      </div>
      {geoMode === "live" && geoInfo.state === "off" && <LocationHelp why={geoInfo.why || "weak"} retry={() => geoRunRef.current?.()} />}
      <div style={{ marginTop: 12, display: "flex", gap: 9, justifyContent: "center", flexWrap: "wrap" }}>
        <Chip kind={faceReady ? "info" : "pend"} icon="camera">{faceReady ? "Face ready" : "Face pending"}</Chip>
      </div>
    </div>
  );
}

function attendanceStatusLabel(a: any) {
  // Present is Present, full stop - no "(Missing Mark Out)" / "(Early Going)" /
  // etc. suffix, regardless of how the day got resolved. Only non-Present
  // statuses (Half Day, Absent) still show what caused them, since that's the
  // useful part there.
  if (String(a.status || "").toLowerCase() === "present") return a.status;
  const tags: string[] = [];
  if (a.regularization_issue_type) tags.push(a.regularization_issue_type);
  else {
    if (a.late_entry) tags.push("Late Coming");
    if (a.early_exit) tags.push("Early Going");
  }
  return tags.length ? `${a.status} (${tags.join(", ")})` : a.status;
}

function attendanceChipKind(status: string) {
  const s = String(status || "").toLowerCase();
  if (s.includes("present")) return "ok";
  if (s.includes("absent")) return "err";
  return "pend";
}

const ACAL_LEGEND: { key: string; label: string }[] = [
  { key: "present", label: "Present" }, { key: "absent", label: "Absent" }, { key: "half_day", label: "Half Day" },
  { key: "leave", label: "Leave" }, { key: "holiday", label: "Holiday" },
];

// Employee-wise attendance calendar: green = Present, red = Absent, yellow = Half Day (+ leave / holiday / no record).
// An employee sees their own calendar; a department head (own team) and HR/Admin can pick an employee.
function AttendanceCalendar({ caps, flash, onEmployee }: any) {
  const nowIst = istNow();
  const curMonth = `${nowIst.getFullYear()}-${String(nowIst.getMonth() + 1).padStart(2, "0")}`;
  const [month, setMonth] = useState(curMonth);
  const [employee, setEmployee] = useState("");
  const [employees, setEmployees] = useState<any[]>([]);
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [pendingAction, setPendingAction] = useState("");
  const [remark, setRemark] = useState("");
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const canPick = Boolean(caps?.can_view_admin);
  useEffect(() => {
    if (!canPick) return;
    call(API.getEmployeeList, { team_only: 1 }).then((r: any) => setEmployees(r.employees || [])).catch(() => undefined);
  }, [canPick]);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    call(API.getAttendanceCalendar, { month, employee })
      .then((r: any) => { if (!cancelled) setData(r); })
      .catch((error: any) => { if (!cancelled) { setData(null); flash("Calendar", cleanErrorMessage(error)); } })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [month, employee, reloadKey]);
  useEffect(() => { setSelected(""); setPendingAction(""); setRemark(""); }, [month, employee]);
  // 16 Dec 2026: tell the History screen who is picked (and which month), so the check-in list below shows the same person
  useEffect(() => {
    if (!onEmployee) return;
    const e = employees.find((x: any) => x.name === employee);
    onEmployee(employee, e ? (e.employee_name || e.label || employee) : employee, month);
  }, [employee, month, employees.length]);
  const [yy, mm] = month.split("-").map(Number);
  const shiftMonth = (delta: number) => {
    const t = yy * 12 + (mm - 1) + delta;
    const next = `${Math.floor(t / 12)}-${String((t % 12) + 1).padStart(2, "0")}`;
    if (next <= curMonth) setMonth(next);
  };
  const lead = new Date(yy, mm - 1, 1).getDay();
  const days: any[] = data?.days || [];
  const cells: (any | null)[] = [...Array(lead).fill(null), ...days];
  const sel = days.find((d) => d.date === selected);
  const todayIso = `${curMonth}-${String(nowIst.getDate()).padStart(2, "0")}`;
  const summary = data?.summary || {};
  const countFor = (key: string) => summary[key] ?? 0;
  const selLabel = sel ? new Date(`${sel.date}T00:00:00`).toLocaleDateString("en-IN", { weekday: "long" }) + ", " + fmtDMY(sel.date) : "";
  const kindOf = (s: string) => s === "present" ? "ok" : s === "absent" ? "err" : s === "half_day" || s === "pending" ? "pend" : "info";
  const submitChange = async () => {
    if (!remark.trim()) { flash("Remark required", "Please enter a remark (reason) for the change."); return; }
    const res = await runAction("att-change", async () => pendingAction === "Absent2" ? call(API.markEmployeeAbsentTwoDays, { employee: data.employee, date: sel.date, remark: remark.trim() }) : call(API.changeEmployeeAttendance, { employee: data.employee, date: sel.date, status: pendingAction, remark: remark.trim() }),
      { successTitle: "Attendance updated", successMessage: pendingAction === "Absent2" ? "2 days marked Absent." : pendingAction === "Restore" ? "Original attendance restored." : `Marked ${pendingAction}.`, errorTitle: "Update failed" });
    if (res) { setPendingAction(""); setRemark(""); setReloadKey((k) => k + 1); }
  };
  return <>
    {canPick && <Select label="Employee" icon="user" value={employee} onChange={(v: string) => setEmployee(v)}
      options={[{ value: "", label: "My attendance", description: "" }, ...employees.map((e: any) => ({ value: e.name, label: e.label || e.employee_name || e.name, description: e.description || e.name }))]} />}
    <div className="card" style={{ marginTop: canPick ? 12 : 0 }}>
      <div className="acal-nav">
        <button type="button" aria-label="Previous month" onClick={() => shiftMonth(-1)}>‹</button>
        <strong>{CAL_MONTHS[mm - 1]} {yy}</strong>
        <button type="button" aria-label="Next month" disabled={month >= curMonth} onClick={() => shiftMonth(1)}>›</button>
      </div>
      {data && !data.is_self && <div className="acal-who"><Ic name="user" /> {data.employee_name} · {data.employee}</div>}
      <div className="acal-grid" style={{ opacity: loading ? 0.55 : 1 }}>
        {CAL_DOW.map((d) => <div className="acal-dow" key={d}>{d}</div>)}
        {cells.map((d, i) => d === null ? <span key={`b${i}`} /> :
          <button type="button" key={d.date} className={`acal-d ${d.status}${d.date === todayIso ? " today" : ""}${d.date === selected ? " sel" : ""}`} onClick={() => { setPendingAction(""); setRemark(""); setSelected(d.date === selected ? "" : d.date); }}>{Number(d.date.slice(8, 10))}</button>)}
      </div>
      <div className="acal-legend">
        {ACAL_LEGEND.map((l) => <span key={l.key}><i className={`acal-sw ${l.key}`} />{l.label} <b>{countFor(l.key)}</b></span>)}
      </div>
      {countFor("no_record") > 0 && <div style={{ fontSize: 11, color: "var(--faint)", marginTop: 8 }}>{countFor("no_record")} day(s) have no attendance record.</div>}
    </div>
    {sel ? <div className="card" style={{ marginTop: 12 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, justifyContent: "space-between" }}>
        <strong style={{ fontSize: 13.5 }}>{selLabel}</strong>
        {sel.label ? <Chip kind={kindOf(sel.status)}>{sel.label}</Chip> : null}
      </div>
      <div className="grid2" style={{ marginTop: 12 }}>
        <Stat icon="clock" label="In" value={<span style={{ fontSize: 17 }}>{sel.in || "—"}</span>} />
        <Stat icon="clock" label="Out" value={<span style={{ fontSize: 17 }}>{sel.out || "—"}</span>} />
      </div>
      <div style={{ marginTop: 10, display: "flex", gap: 8, flexWrap: "wrap" }}>
        {sel.hours ? <Chip kind="info" icon="clock">Worked {sel.hours}</Chip> : null}
        {sel.late ? <Chip kind="pend">Late coming</Chip> : null}
        {sel.early ? <Chip kind="pend">Early going</Chip> : null}
        {sel.issue ? <Chip kind="pend">{sel.issue}</Chip> : null}
        {sel.leave_type ? <Chip kind="info" icon="leaf">{sel.leave_type}</Chip> : null}
        {sel.nhd ? <Chip kind="ok" icon="check">National Holiday Duty{sel.nhd_holiday ? ` · ${sel.nhd_holiday}` : ""}</Chip> : (sel.nhd_holiday ? <Chip kind="info">National Holiday · {sel.nhd_holiday}</Chip> : null)}
        {sel.shift ? <Chip kind="info">{sel.shift}</Chip> : null}
      </div>
      {sel.manual ? <div className="acal-manual"><strong>Changed by {sel.manual.by}</strong>{sel.manual.from ? ` (was ${sel.manual.from})` : ""}<div>{sel.manual.remark}</div></div> : null}
      {(sel.actions || []).length ? <div style={{ marginTop: 12 }}>
        {pendingAction ? <>
          <div style={{ fontSize: 12, color: "var(--muted)", marginBottom: 4 }}>{pendingAction === "Restore" ? "Restore the original attendance" : `Mark ${pendingAction === "Absent2" ? "2 Days Absent (this day + next day)" : pendingAction}`} · {selLabel}</div>
          <Field label="Remark (required)" value={remark} onChange={setRemark} placeholder="Reason (e.g. work not done / forgot to punch)" />
          <div style={{ display: "flex", gap: 9, marginTop: 10 }}>
            <button className="btn ghost" type="button" disabled={isAnyBusy} onClick={() => { setPendingAction(""); setRemark(""); }}>Cancel</button>
            <button className="btn" type="button" disabled={isAnyBusy || !remark.trim()} onClick={submitChange}>{isBusy("att-change") ? "Saving…" : "Confirm"}</button>
          </div>
        </> : <div style={{ display: "flex", gap: 9, flexWrap: "wrap" }}>
          {sel.actions.map((a: string) => <button key={a} className={`btn ${a === "Restore" ? "ghost" : a === "Present" ? "ok" : "danger"} sm`} style={{ width: "auto", padding: "0 14px" }} type="button" onClick={() => setPendingAction(a)}>{a === "Restore" ? "Restore original" : `Mark ${a}`}</button>)}
          {data?.two_day_absent && sel.actions.includes("Absent") ? <button className="btn danger sm" style={{ width: "auto", padding: "0 14px" }} type="button" onClick={() => setPendingAction("Absent2")}>Mark 2 Days Absent</button> : null}
        </div>}
      </div> : null}
    </div> : <div style={{ fontSize: 11.5, color: "var(--faint)", textAlign: "center", marginTop: 10 }}>Tap a date to see the details.</div>}
  </>;
}

function History({ data, caps, flash }: any) {
  // 16 Dec 2026: an employee picked in the calendar -> the check-ins below are HIS (for the calendar's month), not the viewer's own
  const [who, setWho] = useState<{ id: string; name: string; month: string } | null>(null);
  const [other, setOther] = useState<any>(null);
  const onEmployee = (id: string, name: string, month: string) => setWho((cur) => (!id ? null : cur && cur.id === id && cur.month === month && cur.name === name ? cur : { id, name, month }));
  useEffect(() => {
    if (!who) { setOther(null); return; }
    let cancelled = false;
    setOther(null);
    const [y, m] = who.month.split("-").map(Number);
    const last = new Date(y, m, 0).getDate();
    const todayIso = localToday();
    const end = `${who.month}-${String(last).padStart(2, "0")}`;
    call(API.getAttendanceHistory, { employee: who.id, from_date: `${who.month}-01`, to_date: end > todayIso ? todayIso : end })
      .then((r: any) => { if (!cancelled) setOther(r); })
      .catch((error: any) => { if (!cancelled) flash("Check-ins", cleanErrorMessage(error)); });
    return () => { cancelled = true; };
  }, [who?.id, who?.month]);
  const shown = who ? (other || {}) : data;
  const checkins = shown?.checkins || [];
  const attendance = shown?.attendance || [];
  const present = attendance.filter((a: any) => String(a.status).toLowerCase().includes("present")).length;
  const calendar = <AttendanceCalendar caps={caps} flash={flash} onEmployee={onEmployee} />;
  const attendanceByDate: Record<string, any> = {};
  attendance.forEach((a: any) => { attendanceByDate[String(a.attendance_date)] = a; });
  return <>
    {calendar}
    <div className="sec-lab">{who ? <><span>Recent check-ins</span> <span className="num" style={{ color: "var(--faint)" }} data-no-tr>{who.name}</span></> : "My recent check-ins"}</div>
    <div className="grid2">
      <Stat icon="check" label="Present" value={present || attendance.length || 0} small={attendance.length ? `/${attendance.length}` : ""} />
      <Stat icon="clock" label="Records" value={checkins.length} />
    </div>
    <div className="sec-lab">Recent checkins</div>
    <div className="card list" style={{ padding: "4px 15px" }}>
      {checkins.length ? checkins.map((row: any) => {
        const a = attendanceByDate[String(row.time).slice(0, 10)];
        return <div className="row" key={row.name}><div className="date" style={{ width: 76 }}>{fmtDMY(row.time)}</div><div className="mid"><strong>{row.log_type}</strong><span>{String(row.time).slice(11, 16)}</span></div><Chip kind={a ? attendanceChipKind(a.status) : "pend"}>{a ? attendanceStatusLabel(a) : "Pending"}</Chip></div>;
      }) : <div className="empty"><h3>No records</h3><p>No attendance records found.</p></div>}
    </div>
  </>;
}

function Leave({ data, caps, flash, reload, me }: any) {
  const [form, setForm] = useState({ employee: "", leave_type: "", from_date: localToday(), to_date: localToday(), reason: "", half_day: false, half_day_date: "", half_day_type: "First Half", attachment: "" });
  const [attachmentName, setAttachmentName] = useState("");
  const [attachmentBusy, setAttachmentBusy] = useState(false);
  const onAttachmentChange = async (e: any) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setAttachmentBusy(true);
    try {
      const url = await uploadFile(file);
      setForm((f: any) => ({ ...f, attachment: url }));
      setAttachmentName(file.name);
    } catch (err) {
      flash("Upload failed", cleanErrorMessage(err));
    } finally {
      setAttachmentBusy(false);
    }
  };
  const clearAttachment = () => { setForm((f: any) => ({ ...f, attachment: "" })); setAttachmentName(""); };
  const [detail, setDetail] = useState<any>(null);
  const [waShare, setWaShare] = useState<any>(null);
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const canSelectEmployee = Boolean(caps?.can_apply_leave_for_others);
  // Employees can back-date up to LEAVE_BACKDATE_ALLOWED_DAYS (forgot to apply, or
  // applying same-morning for today) - backend enforces the same limit, and routes
  // any such application straight to HR instead of Dept Head/MD. Admins may
  // back-date further on behalf of others. "To" can never be before "From".
  const LEAVE_BACKDATE_ALLOWED_DAYS = 7;
  const toISODate = (d: Date) => { const p = (n: number) => String(n).padStart(2, "0"); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`; };
  const todayStr = toISODate(new Date());
  const earliestBackdateStr = (() => { const d = new Date(); d.setDate(d.getDate() - LEAVE_BACKDATE_ALLOWED_DAYS); return toISODate(d); })();
  const minFrom = canSelectEmployee ? undefined : earliestBackdateStr;
  const isUrgent = !!(form.from_date && form.from_date <= todayStr);
  // Setting From also drags To forward if To is now earlier than From.
  const setFromDate = (v: string) => setForm((f: any) => ({ ...f, from_date: v, to_date: f.to_date && v && f.to_date < v ? v : f.to_date }));
  // Default the employee to the logged-in user. Admins can change it; a plain
  // employee sees their own (fixed) and the payload always resolves to them.
  useEffect(() => {
    if (me?.employee) setForm((f: any) => (f.employee ? f : { ...f, employee: me.employee }));
  }, [me?.employee]);
  // Half day is only valid for a single-day leave (From === To). Force it off otherwise.
  const singleDay = !!(form.from_date && form.to_date && form.from_date === form.to_date);
  useEffect(() => { if (!singleDay && form.half_day) setForm((f: any) => ({ ...f, half_day: false, half_day_date: "" })); }, [singleDay]);
  // Requested day count, mirroring the backend's own calc (api.py _check_casual_monthly_cap):
  // half day = 0.5, otherwise inclusive day span. Casual Leave is disabled beyond the cap.
  const requestedDays = form.half_day && singleDay
    ? 0.5
    : (form.from_date && form.to_date ? Math.round((new Date(form.to_date).getTime() - new Date(form.from_date).getTime()) / 86400000) + 1 : 0);
  // If Casual Leave is selected and the range grows past the cap (e.g. extending
  // "To" after picking CL for a short leave), clear the now-invalid selection.
  useEffect(() => {
    const selected = (data.selectable || []).find((t: any) => t.leave_type === form.leave_type);
    const isCasual = String(selected?.leave_type_name || selected?.leave_type || "").toLowerCase() === "casual leave";
    if (isCasual && requestedDays > CASUAL_LEAVE_MONTHLY_CAP) setForm((f: any) => ({ ...f, leave_type: "" }));
  }, [requestedDays]);
  const submit = async () => {
    const missing: string[] = [];
    if (!form.leave_type) missing.push("Leave type");
    if (!form.from_date) missing.push("From date");
    if (!form.to_date) missing.push("To date");
    if (form.half_day && !form.half_day_date) missing.push("Half day date");
    if (!String(form.reason || "").trim()) missing.push("Reason");
    if (missing.length) { flash("Required fields", `${missing.join(", ")} ${missing.length > 1 ? "are" : "is"} required.`); return; }
    if (form.from_date > form.to_date) { flash("Invalid dates", "From Date cannot be after To Date."); return; }
    if (form.half_day && !singleDay) { flash("Half day", "Half day can only be applied on a single-day leave (From and To same day)."); return; }
    const result = await runAction("submit-leave", async () => {
      const base = canSelectEmployee ? form : { ...form, employee: undefined };
      const payload = { ...base, half_day_date: form.half_day ? form.from_date : "" };
      const response = await call(API.applyLeave, payload);
      await reload();
      return response;
    }, { successTitle: "Leave submitted", errorTitle: "Leave failed" });
    if (result) { setForm({ employee: me?.employee || "", leave_type: "", from_date: localToday(), to_date: localToday(), reason: "", half_day: false, half_day_date: "", half_day_type: "First Half", attachment: "" }); setAttachmentName(""); if ((result as any).whatsapp?.text) setWaShare((result as any).whatsapp); }
  };
  const cancelLeave = async (name: string) => {
    // reload() runs even on failure (e.g. "this request no longer exists") so a
    // stale row referencing an already-deleted record clears itself from the
    // list instead of staying stuck there for the user to keep tapping.
    const res: any = await runAction(`cancel-${name}`, async () => await call(API.cancelLeave, { name }), { successTitle: "Leave cancelled", successMessage: "Leave request updated.", errorTitle: "Cancel failed" });
    reload();
    if (res?.whatsapp?.text) setWaShare({ ...res.whatsapp, title: "Leave cancelled" });
  };
  const balances = data.balances || [];
  const selectable = data.selectable || [];
  // Live balance note for the currently-selected leave type.
  const selectedType = selectable.find((t: any) => t.leave_type === form.leave_type);
  const balanceHint = !form.leave_type
    ? ""
    : selectedType
      ? (selectedType.hide_balance ? "" : selectedType.unlimited
          ? "This leave type has no balance limit."
          : selectedType.has_allocation === false
            ? "You have no allocation for this leave type — it may be rejected. Contact HR."
            : `Balance: ${Number(selectedType.balance ?? 0)} day${Number(selectedType.balance ?? 0) === 1 ? "" : "s"} remaining.`)
      : "";
  return <>
    {balances.length > 0 && <div className="grid2">{dedupeByLabel(balances.map((b: any) => ({ ...b, label: b.leave_type_name || b.leave_type }))).slice(0, 2).map((b: any, i: number) => <Stat key={i} label={b.leave_type_name || b.leave_type} value={Number(b.balance ?? b.total_leaves_allocated ?? 0)} small=" left" />)}</div>}
    <div className="card" style={{ marginTop: balances.length ? 12 : 0 }}>
      {canSelectEmployee
        ? <Select label="Employee" value={form.employee} onChange={(v: string) => setForm({ ...form, employee: v })} options={(data.employees || []).map((e: any) => ({ value: e.name, label: e.employee_name || e.name, description: e.description || e.name }))} />
        : <div className="field"><label>Employee</label><div className="inp" style={{ opacity: 0.9 }}><Ic name="user" /><span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{me?.employee_name || me?.employee || "You"}</span></div></div>}
      <Select label="Leave type" value={form.leave_type} onChange={(v: string) => setForm({ ...form, leave_type: v })} options={buildLeaveTypeOptions(data.selectable, data.types, requestedDays)} />
      <div style={{ fontSize: 11, color: "var(--faint)", marginTop: 4 }}>You can take up to {CASUAL_LEAVE_MONTHLY_CAP} Casual Leave days and unlimited Privilege Leave (balance permitting) per month.</div>
      {balanceHint && <div style={{ fontSize: 11.5, color: "var(--muted)", marginTop: 4 }}>{balanceHint}</div>}
      <div className="grid2" style={{ marginTop: 13 }}>
        <Field label="From" icon="calendar" type="date" value={form.from_date} min={minFrom} onChange={setFromDate} />
        <Field label="To" icon="calendar" type="date" value={form.to_date} min={form.from_date || minFrom} onChange={(v: string) => setForm({ ...form, to_date: v })} />
      </div>
      {null}
      <label style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 13, color: "var(--muted)", fontSize: 12.5, fontWeight: 600, opacity: singleDay ? 1 : 0.5 }}>
        <input type="checkbox" style={{ accentColor: "var(--iris)" }} disabled={!singleDay} checked={form.half_day} onChange={(e) => setForm({ ...form, half_day: e.target.checked, half_day_date: e.target.checked ? form.from_date : "" })} /> Half day
      </label>
      {!singleDay && <div style={{ fontSize: 11.5, color: "var(--muted)", marginTop: 4 }}>Half day only for a single-day leave (From and To same day).</div>}
      {form.half_day && singleDay && <Select label="Half day type" value={form.half_day_type} onChange={(v: string) => setForm({ ...form, half_day_type: v })} options={["First Half", "Second Half"]} />}
      <Field label="Reason (required)" value={form.reason} onChange={(v: string) => setForm({ ...form, reason: v })} placeholder="Why do you need this leave?" />
      <div className="field">
        <label>Attachment (optional)</label>
        <div className="inp" style={{ justifyContent: "space-between" }}>
          <label style={{ display: "flex", alignItems: "center", gap: 8, flex: 1, minWidth: 0, cursor: attachmentBusy ? "default" : "pointer" }}>
            <Ic name="paperclip" />
            <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: attachmentName ? "inherit" : "var(--faint)" }}>
              {attachmentBusy ? "Uploading…" : (attachmentName || "Attach medical certificate, etc.")}
            </span>
            <input type="file" accept="image/*,.pdf" style={{ display: "none" }} onChange={onAttachmentChange} disabled={attachmentBusy} />
          </label>
          {form.attachment && !attachmentBusy && <button type="button" className="ibtn" aria-label="Remove attachment" onClick={clearAttachment}><Ic name="close" /></button>}
        </div>
      </div>
      <ApproverHint text={caps?.my_approvers?.leave} />
      <div style={{ marginTop: 16 }}><button className="btn" type="button" disabled={isAnyBusy} onClick={submit}><Ic name="check" /> {isBusy("submit-leave") ? "Submitting…" : "Submit leave request"}</button></div>
    </div>
    <div className="sec-lab">My requests</div>
    {(data.leaves || []).length ? data.leaves.map((l: any) => {
      const st = l.approval_status || l.jew_hrms_approval_status || l.status;
      const kind = statusChipKind(st);
      return <div className="qrow" key={l.name} role="button" tabIndex={0} style={{ cursor: "pointer" }} onClick={() => setDetail(l)} onKeyDown={(e) => { if (e.key === "Enter") setDetail(l); }}>
        <div className="qa"><Ic name={kind === "ok" ? "check" : kind === "err" ? "close" : "clock"} /></div>
        <div className="qt"><strong>{l.leave_type}{l.half_day ? " · Half day" : ""}</strong><span>{fmtDMY(l.from_date)} → {fmtDMY(l.to_date)}</span><PendingWith text={l.pending_with} /></div>
        {/approved|reject|cancel/i.test(st) ? <Chip kind={kind}>{st}</Chip>
          : <button className="btn danger sm" style={{ width: "auto", padding: "0 12px" }} type="button" disabled={isAnyBusy} onClick={(e) => { e.stopPropagation(); cancelLeave(l.name); }}>{isBusy(`cancel-${l.name}`) ? "…" : "Cancel"}</button>}
      </div>;
    }) : <div className="empty"><h3>No requests</h3><p>No leave requests yet.</p></div>}
    {waShare && <WhatsAppSheet wa={waShare} flash={flash} heading={waShare.title || "Leave submitted"} onClose={() => setWaShare(null)} />}
    {detail && <LeaveDetailSheet leave={detail} data={data} flash={flash} onClose={() => setDetail(null)}
      onCancelLeave={async (name: string) => { await cancelLeave(name); setDetail(null); }}
      onSaved={async (w?: any) => { setDetail(null); await reload(); if (w?.text) setWaShare(w); }} />}
  </>;
}

function LeaveDetailSheet({ leave, data, flash, onClose, onCancelLeave, onSaved }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const [editMode, setEditMode] = useState(false);
  const [form, setForm] = useState<any>({
    leave_type: leave.leave_type || "", from_date: leave.from_date || "", to_date: leave.to_date || "",
    half_day: !!leave.half_day, half_day_date: leave.half_day_date || leave.from_date || "",
    half_day_type: leave.custom_half_day_type || "First Half", reason: leave.description || "", attachment: leave.attachment || ""
  });
  const [attachmentName, setAttachmentName] = useState(leave.attachment ? String(leave.attachment).split("/").pop() : "");
  const [attachmentBusy, setAttachmentBusy] = useState(false);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewType, setPreviewType] = useState("");
  const [previewBusy, setPreviewBusy] = useState(false);
  const [waShare, setWaShare] = useState<any>(null);
  const openWhatsApp = async (kind?: string) => {
    const r: any = await runAction("leave-whatsapp", async () => kind ? call(API.getRequestWhatsapp, { kind, name: leave.name }) : call(API.getLeaveWhatsapp, { name: leave.name }), { errorTitle: "WhatsApp" });
    if (r?.whatsapp?.text) setWaShare(r.whatsapp);
  };
  const [cancelReqMode, setCancelReqMode] = useState(false);
  const [cancelForm, setCancelForm] = useState({ from_date: leave.from_date || "", to_date: leave.to_date || "", reason: "" });
  const isCancelPending = leave.jew_cancel_status === "Pending HR Approval";
  const closePreview = () => { if (previewUrl) URL.revokeObjectURL(previewUrl); setPreviewUrl(null); setPreviewType(""); };
  useEffect(() => () => { if (previewUrl) URL.revokeObjectURL(previewUrl); }, [previewUrl]);
  const viewAttachment = async () => {
    if (!leave.attachment || previewBusy) return;
    setPreviewBusy(true);
    try {
      const res = await fetch(leave.attachment, { credentials: "include" });
      if (!res.ok) throw new Error("Unable to load attachment.");
      const blob = await res.blob();
      setPreviewUrl(URL.createObjectURL(blob));
      setPreviewType(blob.type || "");
    } catch (err) {
      flash("Attachment failed", cleanErrorMessage(err));
    } finally {
      setPreviewBusy(false);
    }
  };
  const singleDay = !!(form.from_date && form.to_date && form.from_date === form.to_date);
  useEffect(() => { if (!singleDay && form.half_day) setForm((f: any) => ({ ...f, half_day: false, half_day_date: "" })); }, [singleDay]);
  const requestedDays = form.half_day && singleDay
    ? 0.5
    : (form.from_date && form.to_date ? Math.round((new Date(form.to_date).getTime() - new Date(form.from_date).getTime()) / 86400000) + 1 : 0);
  const onAttachmentChange = async (e: any) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setAttachmentBusy(true);
    try {
      const url = await uploadFile(file);
      setForm((f: any) => ({ ...f, attachment: url }));
      setAttachmentName(file.name);
    } catch (err) {
      flash("Upload failed", cleanErrorMessage(err));
    } finally {
      setAttachmentBusy(false);
    }
  };
  const st = leave.approval_status || leave.jew_hrms_approval_status || leave.status;
  const kind = statusChipKind(st);
  const save = async () => {
    if (!form.leave_type || !form.from_date || !form.to_date) { flash("Required fields", "Leave type, From date and To date are required."); return; }
    if (!String(form.reason || "").trim()) { flash("Required fields", "Reason is required."); return; }
    if (form.from_date > form.to_date) { flash("Invalid dates", "From Date cannot be after To Date."); return; }
    const result = await runAction("save-leave-edit", async () => {
      const payload = { name: leave.name, ...form, half_day_date: form.half_day ? form.from_date : "" };
      return await call(API.updateLeave, payload);
    }, { successTitle: "Leave updated", errorTitle: "Update failed" });
    if (result) await onSaved();
  };
  const requestCancellation = async () => {
    if (!cancelForm.from_date || !cancelForm.to_date) { flash("Required fields", "From date and To date are required."); return; }
    if (cancelForm.from_date > cancelForm.to_date) { flash("Invalid dates", "From Date cannot be after To Date."); return; }
    if (!cancelForm.reason.trim()) { flash("Reason required", "Please enter a reason for the cancellation."); return; }
    const result = await runAction("request-cancel", async () => {
      return await call(API.requestLeaveCancellation, { name: leave.name, from_date: cancelForm.from_date, to_date: cancelForm.to_date, reason: cancelForm.reason });
    }, { successTitle: "Cancellation requested", successMessage: "Sent to HR for approval.", errorTitle: "Request failed" });
    if (result) await onSaved((result as any).whatsapp?.text ? { ...(result as any).whatsapp, title: "Cancellation request sent" } : undefined);
  };
  return <>
    {waShare && <WhatsAppSheet wa={waShare} flash={flash} onClose={() => setWaShare(null)} />}
    {createPortal(
    <div className="sheet-layer" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !isAnyBusy) onClose(); }}>
      <div className="sheet" role="dialog" aria-modal="true" aria-label="Leave request">
        <div className="sheet-head"><strong>{editMode ? "Edit leave request" : cancelReqMode ? "Request cancellation" : "Leave request"}</strong><button className="ibtn" type="button" aria-label="Close" disabled={isAnyBusy} onClick={onClose}><Ic name="close" /></button></div>
        <div className="sheet-body">
          {!editMode && !cancelReqMode ? <>
            <div className="sheet-row"><span>Leave type</span><span>{leave.leave_type}</span></div>
            <div className="sheet-row"><span>Dates</span><span>{fmtDMY(leave.from_date)} → {fmtDMY(leave.to_date)}{leave.half_day ? " · Half day" : ""}</span></div>
            <div className="sheet-row"><span>Status</span><span><Chip kind={kind}>{st}</Chip></span></div>
            {leave.description && <div className="sheet-row"><span>Reason</span><span>{leave.description}</span></div>}
            {leave.reject_reason && <div className="sheet-row"><span>Reject reason</span><span>{leave.reject_reason}</span></div>}
            {leave.attachment && <div className="sheet-row"><span>Attachment</span><span><button type="button" onClick={viewAttachment} disabled={previewBusy} style={{ background: "none", border: "none", padding: 0, color: "var(--iris)", fontWeight: 600, fontSize: "inherit", cursor: previewBusy ? "default" : "pointer" }}>{previewBusy ? "Loading…" : "View file"}</button></span></div>}
            {isCancelPending && <div className="sheet-row"><span>Cancellation</span><span><Chip kind="pend">Pending HR Approval</Chip></span></div>}
            {leave.jew_cancel_status === "Rejected" && leave.jew_cancel_remarks && <div className="sheet-row"><span>Cancellation rejected</span><span>{leave.jew_cancel_remarks}</span></div>}
            <div style={{ display: "flex", gap: 10, marginTop: 16 }}>
              {leave.editable && <button className="btn" type="button" style={{ flex: 1 }} onClick={() => setEditMode(true)}><Ic name="pen" /> Edit</button>}
              {/approved/i.test(st) && !isCancelPending && <button className="btn ghost" type="button" style={{ flex: 1 }} onClick={() => { setCancelForm({ from_date: leave.from_date, to_date: leave.to_date, reason: "" }); setCancelReqMode(true); }}>Request cancellation</button>}
              {!/approved|reject|cancel/i.test(st) && <button className="btn danger" type="button" style={{ flex: 1 }} disabled={isAnyBusy} onClick={() => onCancelLeave(leave.name)}>Cancel request</button>}
            </div>
            {!/reject/i.test(st) && <div style={{ marginTop: 10, display: "grid", gap: 10 }}>
              {/cancel/i.test(st)
                ? <button className="btn ghost" type="button" disabled={isAnyBusy} onClick={() => openWhatsApp("leave_cancelled")}><Ic name="send" /> {isBusy("leave-whatsapp") ? "Preparing…" : "Send cancelled message to WhatsApp"}</button>
                : <>
                    <button className="btn ghost" type="button" disabled={isAnyBusy} onClick={() => openWhatsApp()}><Ic name="send" /> {isBusy("leave-whatsapp") ? "Preparing…" : "Send to WhatsApp group"}</button>
                    {isCancelPending && <button className="btn ghost" type="button" disabled={isAnyBusy} onClick={() => openWhatsApp("leave_cancel_request")}><Ic name="send" /> Send cancellation request to WhatsApp</button>}
                  </>}
            </div>}
          </> : editMode ? <>
            <Select label="Leave type" value={form.leave_type} onChange={(v: string) => setForm({ ...form, leave_type: v })} options={buildLeaveTypeOptions(data.selectable, data.types, requestedDays)} />
            <div className="grid2" style={{ marginTop: 13 }}>
              <Field label="From" icon="calendar" type="date" value={form.from_date} onChange={(v: string) => setForm((f: any) => ({ ...f, from_date: v, to_date: f.to_date && v && f.to_date < v ? v : f.to_date }))} />
              <Field label="To" icon="calendar" type="date" value={form.to_date} min={form.from_date} onChange={(v: string) => setForm({ ...form, to_date: v })} />
            </div>
            <label style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 13, color: "var(--muted)", fontSize: 12.5, fontWeight: 600, opacity: singleDay ? 1 : 0.5 }}>
              <input type="checkbox" style={{ accentColor: "var(--iris)" }} disabled={!singleDay} checked={form.half_day} onChange={(e) => setForm({ ...form, half_day: e.target.checked, half_day_date: e.target.checked ? form.from_date : "" })} /> Half day
            </label>
            {form.half_day && singleDay && <Select label="Half day type" value={form.half_day_type} onChange={(v: string) => setForm({ ...form, half_day_type: v })} options={["First Half", "Second Half"]} />}
            <Field label="Reason (required)" value={form.reason} onChange={(v: string) => setForm({ ...form, reason: v })} placeholder="Why do you need this leave?" />
            <div className="field">
              <label>Attachment (optional)</label>
              <div className="inp" style={{ justifyContent: "space-between" }}>
                <label style={{ display: "flex", alignItems: "center", gap: 8, flex: 1, minWidth: 0, cursor: attachmentBusy ? "default" : "pointer" }}>
                  <Ic name="paperclip" />
                  <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: attachmentName ? "inherit" : "var(--faint)" }}>
                    {attachmentBusy ? "Uploading…" : (attachmentName || "Attach medical certificate, etc.")}
                  </span>
                  <input type="file" accept="image/*,.pdf" style={{ display: "none" }} onChange={onAttachmentChange} disabled={attachmentBusy} />
                </label>
                {form.attachment && !attachmentBusy && <button type="button" className="ibtn" aria-label="Remove attachment" onClick={() => { setForm((f: any) => ({ ...f, attachment: "" })); setAttachmentName(""); }}><Ic name="close" /></button>}
              </div>
            </div>
            <div style={{ display: "flex", gap: 10, marginTop: 16 }}>
              <button className="btn ghost" type="button" style={{ flex: 1 }} disabled={isAnyBusy} onClick={() => setEditMode(false)}>Discard</button>
              <button className="btn" type="button" style={{ flex: 1 }} disabled={isAnyBusy || attachmentBusy} onClick={save}><Ic name="check" /> {isBusy("save-leave-edit") ? "Saving…" : "Save changes"}</button>
            </div>
          </> : <>
            <div style={{ fontSize: 11.5, color: "var(--muted)", marginBottom: 4 }}>Approved period: {fmtDMY(leave.from_date)} → {fmtDMY(leave.to_date)}. Cancel the whole leave, or just part of it.</div>
            <div className="grid2">
              <Field label="Cancel from" icon="calendar" type="date" value={cancelForm.from_date} min={leave.from_date} max={leave.to_date} onChange={(v: string) => setCancelForm((f: any) => ({ ...f, from_date: v, to_date: f.to_date && v && f.to_date < v ? v : f.to_date }))} />
              <Field label="Cancel to" icon="calendar" type="date" value={cancelForm.to_date} min={cancelForm.from_date || leave.from_date} max={leave.to_date} onChange={(v: string) => setCancelForm({ ...cancelForm, to_date: v })} />
            </div>
            <Field label="Reason" value={cancelForm.reason} onChange={(v: string) => setCancelForm({ ...cancelForm, reason: v })} placeholder="Why are you cancelling?" />
            <div style={{ display: "flex", gap: 10, marginTop: 16 }}>
              <button className="btn ghost" type="button" style={{ flex: 1 }} disabled={isAnyBusy} onClick={() => setCancelReqMode(false)}>Discard</button>
              <button className="btn" type="button" style={{ flex: 1 }} disabled={isAnyBusy} onClick={requestCancellation}><Ic name="check" /> {isBusy("request-cancel") ? "Sending…" : "Send to HR"}</button>
            </div>
          </>}
        </div>
      </div>
    </div>, document.body)}
    {previewUrl && createPortal(
      <div className="sheet-layer" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) closePreview(); }}>
        <div className="sheet" role="dialog" aria-modal="true" aria-label="Attachment preview">
          <div className="sheet-head"><strong>Attachment</strong><button className="ibtn" type="button" aria-label="Close" onClick={closePreview}><Ic name="close" /></button></div>
          <div className="sheet-body" style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 12 }}>
            {previewType.startsWith("image/")
              ? <img src={previewUrl} alt="Attachment" style={{ maxWidth: "100%", borderRadius: 12 }} />
              : <iframe src={previewUrl} title="Attachment" style={{ width: "100%", height: "60dvh", border: "none", borderRadius: 12, background: "#fff" }} />}
            <a href={previewUrl} download="attachment" className="btn ghost sm" style={{ width: "auto", padding: "0 16px" }}>Download</a>
          </div>
        </div>
      </div>, document.body)}
  </>;
}

function TypeToggle({ label, value, onChange, options }: any) {
  // A plain checkbox-style pair of buttons for a 2-option choice — the searchable
  // dropdown modal used elsewhere is overkill when there are only two options to
  // pick from; tap either one directly.
  return <div className="field">
    <label>{label}</label>
    <div style={{ display: "flex", gap: 9 }}>
      {options.map((o: any) => {
        const val = typeof o === "string" ? o : o.value;
        const optLabel = typeof o === "string" ? o : o.label;
        const disabled = typeof o === "string" ? false : !!o.disabled;
        const note = typeof o === "string" ? "" : o.description;
        const selected = value === val;
        return <button key={val} type="button" disabled={disabled}
          className={`btn sm ${selected ? "" : "ghost"}`}
          style={{ flex: 1, opacity: disabled ? 0.45 : 1 }}
          onClick={() => { if (!disabled) onChange(val); }}>
          {optLabel}{note ? ` (${note})` : ""}
        </button>;
      })}
    </div>
  </div>;
}

function LateEarly({ data, flash, reload, caps }: any) {
  // the staff's own shift: Late Coming starts from his shift start, Early Going from his shift end (he can still change it)
  const shiftTime = (type: string) => String((type === "Early Going" ? data?.shift?.end : data?.shift?.start) || "").slice(0, 5);
  const [form, setForm] = useState({ application_type: "Late Coming", application_date: localToday(), expected_time: shiftTime("Late Coming"), reason: "" });
  useEffect(() => {
    // the shift arrives with the screen's data: fill the time if nothing was typed yet
    if (!form.expected_time && shiftTime(form.application_type)) setForm((f: any) => ({ ...f, expected_time: f.expected_time || shiftTime(f.application_type) }));
  }, [data?.shift?.start, data?.shift?.end]);
  const pickType = (v: string) => setForm((f: any) => ({
    ...f, application_type: v,
    // follow the type only while the time is still the shift default (a time he typed himself stays)
    expected_time: !f.expected_time || f.expected_time === shiftTime(f.application_type) ? shiftTime(v) || f.expected_time : f.expected_time,
  }));
  const [justSubmitted, setJustSubmitted] = useState<any>(null);
  const wa = useRequestWhatsApp("late_early", flash);
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const submit = async () => {
    if (!form.application_date || !form.expected_time || !form.reason) { flash("Required fields", "Date, expected time and reason are required."); return; }
    setJustSubmitted(null);
    const submittedForm = form;
    const result = await runAction("submit-late-early", async () => {
      const response = await call(API.applyLateEarly, form);
      await reload();
      return response;
    }, { successTitle: "Application submitted", errorTitle: "Application failed" });
    if (result) {
      setForm({ application_type: "Late Coming", application_date: localToday(), expected_time: shiftTime("Late Coming"), reason: "" });
      setJustSubmitted(submittedForm);
      if ((result as any).whatsapp?.text) wa.setWaShare({ ...(result as any).whatsapp, title: "Request submitted" });
    }
  };
  const cancelApplication = async (name: string, status: string) => {
    // A reason is always required. Once approved at some level (Pending HR / Approved) it is also e-mailed to the approvers.
    const approvedSomewhere = status !== "Pending";
    const input = window.prompt(approvedSomewhere ? "Reason for cancellation (required - it will be emailed to your approvers)" : "Reason for cancellation (required)");
    if (input === null) return;
    const reason = input.trim();
    if (!reason) { flash("Reason required", "Please enter a reason for the cancellation."); return; }
    const res: any = await runAction(`cancel-${name}`, async () => { const r = await call(API.cancelLateEarly, { name, reason }); reload(); return r; }, { successTitle: "Cancelled", successMessage: approvedSomewhere ? "Application cancelled. Your approvers have been notified." : "Application cancelled.", errorTitle: "Cancel failed" });
    if (res?.whatsapp?.text) wa.setWaShare({ ...res.whatsapp, title: "Application cancelled" });
  };
  const requestCancellation = async (name: string) => {
    const reason = window.prompt("Reason for cancellation") || "";
    if (!reason.trim()) { flash("Reason required", "Please enter a reason for the cancellation."); return; }
    const res: any = await runAction(`requestcancel-${name}`, async () => { const r = await call(API.requestLateEarlyCancellation, { name, reason }); reload(); return r; }, { successTitle: "Cancellation requested", successMessage: "Sent to HR for approval.", errorTitle: "Request failed" });
    if (res?.whatsapp?.text) wa.setWaShare({ ...res.whatsapp, title: "Cancellation request sent" });
  };
  const applications = data.applications || [];
  const thisMonth = today().slice(0, 7);
  const activeThisMonth = (type: string) => applications.filter((a: any) => a.application_type === type && ["Pending", "Pending HR", "Approved"].includes(a.status) && String(a.application_date || "").startsWith(thisMonth)).length;
  const usedLateComing = activeThisMonth("Late Coming");
  const usedEarlyGoing = activeThisMonth("Early Going");
  const LATE_EARLY_MONTHLY_CAP = 2;
  // If the selected type just hit its cap (e.g. a request was submitted while this
  // screen was open), clear the selection rather than leave a disabled type chosen.
  useEffect(() => {
    const capped = (form.application_type === "Late Coming" && usedLateComing >= LATE_EARLY_MONTHLY_CAP)
      || (form.application_type === "Early Going" && usedEarlyGoing >= LATE_EARLY_MONTHLY_CAP);
    if (capped) setForm((f: any) => ({ ...f, application_type: "" }));
  }, [usedLateComing, usedEarlyGoing]);
  return <>
    {justSubmitted && <div className="card" style={{ marginBottom: 12, borderColor: "var(--ok, #1a7f45)" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
        <div className="qa" style={{ width: 34, height: 34, borderRadius: 10, background: "var(--ok-bg, #eaf6ee)", color: "var(--ok, #1a7f45)", display: "grid", placeItems: "center" }}><Ic name="check" style={{ width: 16, height: 16 }} /></div>
        <div style={{ flex: 1 }}>
          <strong style={{ fontSize: 13.5 }}>Submitted</strong>
          <div style={{ fontSize: 11.5, color: "var(--faint)" }}>{justSubmitted.application_type} · {fmtDMY(justSubmitted.application_date)} · pending Department Head review</div>
        </div>
      </div>
    </div>}
    <div className="card accent" style={{ display: "flex", alignItems: "center", gap: 12 }}>
      <div style={{ flex: 1 }}><Chip kind={usedLateComing >= LATE_EARLY_MONTHLY_CAP ? "err" : "pend"} icon="clock">Late Coming: {usedLateComing} of {LATE_EARLY_MONTHLY_CAP}</Chip></div>
      <div style={{ flex: 1 }}><Chip kind={usedEarlyGoing >= LATE_EARLY_MONTHLY_CAP ? "err" : "pend"} icon="clock">Early Going: {usedEarlyGoing} of {LATE_EARLY_MONTHLY_CAP}</Chip></div>
    </div>
    <div className="card" style={{ marginTop: 12 }}>
      <TypeToggle label="Type" value={form.application_type} onChange={pickType} options={[
        { value: "Late Coming", label: "Late Coming", disabled: usedLateComing >= LATE_EARLY_MONTHLY_CAP, description: usedLateComing >= LATE_EARLY_MONTHLY_CAP ? "Limit reached" : "" },
        { value: "Early Going", label: "Early Going", disabled: usedEarlyGoing >= LATE_EARLY_MONTHLY_CAP, description: usedEarlyGoing >= LATE_EARLY_MONTHLY_CAP ? "Limit reached" : "" },
      ]} />
      <div style={{ fontSize: 11, color: "var(--faint)", marginTop: 4 }}>You can request up to {LATE_EARLY_MONTHLY_CAP} Late Coming and {LATE_EARLY_MONTHLY_CAP} Early Going per month.</div>
      <div className="grid2" style={{ marginTop: 13 }}>
        <Field label="Date" icon="calendar" type="date" value={form.application_date} onChange={(v: string) => setForm({ ...form, application_date: v })} />
        <Field label="Expected time" icon="clock" type="time" value={form.expected_time} onChange={(v: string) => setForm({ ...form, expected_time: v })} />
      </div>
      <Field label="Reason (required)" value={form.reason} onChange={(v: string) => setForm({ ...form, reason: v })} placeholder="Why will you be late / need to leave early" />
      <ApproverHint text={caps?.my_approvers?.late_early} />
      <div style={{ marginTop: 16 }}><button className="btn" type="button" disabled={isAnyBusy} onClick={submit}><Ic name="check" /> {isBusy("submit-late-early") ? "Submitting…" : "Submit application"}</button></div>
    </div>
    <div className="sec-lab">My requests</div>
    {applications.length ? applications.map((a: any) => {
      const kind = statusChipKind(a.status);
      return <div className="qrow" key={a.name}>
        <div className="qa"><Ic name={kind === "ok" ? "check" : kind === "err" ? "close" : "clock"} /></div>
        <div className="qt"><strong>{a.application_type}</strong><span>{fmtDMY(a.application_date)} · {a.expected_time}</span><PendingWith text={a.pending_with} /></div>
        {!/reject/i.test(String(a.status)) && (() => {
          const cancelled = /cancel/i.test(String(a.status)), pending = a.status === "Approved" && a.jew_cancel_status === "Pending HR Approval";
          const k = cancelled ? "late_early_cancelled" : pending ? "late_early_cancel_request" : "late_early";
          return <WaButton busy={wa.waBusy === a.name} label={cancelled ? "Send cancelled message to WhatsApp group" : pending ? "Send cancellation request to WhatsApp group" : undefined} onClick={() => wa.openWa(a.name, k)} />;
        })()}
        {(() => {
          const cancelPending = a.status === "Approved" && a.jew_cancel_status === "Pending HR Approval";
          const canCancelNow = a.status === "Pending" || a.status === "Pending HR" || (a.status === "Approved" && !cancelPending && String(a.application_date || "").slice(0, 10) >= today());
          if (canCancelNow) return <button className="btn danger sm" style={{ width: "auto", padding: "0 12px" }} type="button" disabled={isAnyBusy} onClick={() => cancelApplication(a.name, a.status)}>{isBusy(`cancel-${a.name}`) ? "…" : "Cancel"}</button>;
          if (cancelPending) return <Chip kind="pend">Cancel Pending</Chip>;
          if (a.status === "Approved") return <button className="btn ghost sm" style={{ width: "auto", padding: "0 12px" }} type="button" disabled={isAnyBusy} onClick={() => requestCancellation(a.name)}>{isBusy(`requestcancel-${a.name}`) ? "…" : "Request cancel"}</button>;
          return <Chip kind={kind}>{a.status}</Chip>;
        })()}
      </div>;
    }) : <div className="empty"><h3>No requests</h3><p>No Late Coming / Early Going requests yet.</p></div>}
    {wa.waShare && <WhatsAppSheet wa={wa.waShare} flash={flash} heading={wa.waShare.title} onClose={() => wa.setWaShare(null)} />}
  </>;
}

function OnDuty({ data, flash, reload, caps }: any) {
  const DEFAULT_FORM = { from_date: localToday(), to_date: localToday(), explanation: "", from_time: "", to_time: "", od_mode: "full", half_day_date: localToday(), half_day_type: "First Half" };
  const [form, setForm] = useState(DEFAULT_FORM);
  const wa = useRequestWhatsApp("on_duty", flash);
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const setFromDate = (v: string) => setForm((f: any) => ({ ...f, from_date: v, to_date: f.to_date && f.to_date < v ? v : f.to_date, half_day_date: f.half_day_date && (f.half_day_date < v || (f.to_date && f.half_day_date > f.to_date)) ? v : f.half_day_date }));
  const submit = async () => {
    if (!form.from_date || !form.to_date || !form.explanation) { flash("Required fields", "From date, to date and explanation are required."); return; }
    if (form.od_mode === "half" && !form.half_day_date) { flash("Half Day date required", "Please pick which date is the Half Day."); return; }
    if (form.od_mode === "time" && (!form.from_time || !form.to_time)) { flash("Time required", "Please pick From time and To time."); return; }
    const result = await runAction("submit-on-duty", async () => {
      const response = await call(API.requestOnDuty, {
        from_date: form.from_date,
        to_date: form.to_date,
        explanation: form.explanation,
        from_time: form.od_mode === "time" ? fmtTime12(form.from_time) : undefined,
        to_time: form.od_mode === "time" ? fmtTime12(form.to_time) : undefined,
        full_day: form.od_mode === "half" ? 0 : 1,
        half_day_date: form.od_mode === "half" ? form.half_day_date : undefined,
        half_day_part: form.od_mode === "half" ? form.half_day_type : undefined,
      });
      await reload();
      return response;
    }, { successTitle: "Request submitted", successMessage: caps?.my_approvers?.on_duty ? `Sent to ${caps.my_approvers.on_duty}.` : "Your approver has been notified.", errorTitle: "Request failed" });
    if (result) { setForm(DEFAULT_FORM); if ((result as any).whatsapp?.text) wa.setWaShare({ ...(result as any).whatsapp, title: "Request submitted" }); }
  };
  const requests = data.requests || [];
  const pending = data.pending || [];
  const OD_MODES = [
    { key: "full", label: "Full Day" },
    { key: "time", label: "Particular Time" },
    { key: "half", label: "Half Day" },
  ];
  return <>
    {pending.length > 0 && <>
      <div className="sec-lab" style={{ marginTop: 0 }}>Waiting for your approval <span className="num" style={{ color: "var(--faint)" }}>{pending.length}</span></div>
      <OnDutyApproval requests={pending} flash={flash} reload={reload} />
    </>}
    <div className="card">
      <div className="grid2">
        <Field label="From date" icon="calendar" type="date" value={form.from_date} onChange={setFromDate} />
        <Field label="To date" icon="calendar" type="date" value={form.to_date} onChange={(v: string) => setForm((f: any) => ({ ...f, to_date: v }))} />
      </div>
      <div style={{ display: "flex", gap: 8, marginTop: 13 }}>
        {OD_MODES.map((m) => (
          <button key={m.key} type="button" onClick={() => setForm((f: any) => ({ ...f, od_mode: m.key }))}
            style={{
              flex: 1, height: 40, borderRadius: 12, fontSize: 12.5, fontWeight: 600, cursor: "pointer",
              border: form.od_mode === m.key ? "1px solid var(--iris)" : "1px solid var(--hair2)",
              background: form.od_mode === m.key ? "var(--iris)" : "var(--surface)",
              color: form.od_mode === m.key ? "#fff" : "var(--iris)",
            }}>
            {m.label}
          </button>
        ))}
      </div>
      {form.od_mode === "time" && <div className="grid2" style={{ marginTop: 13 }}>
        <Field label="From time" icon="clock" type="time" value={form.from_time} onChange={(v: string) => setForm({ ...form, from_time: v })} />
        <Field label="To time" icon="clock" type="time" value={form.to_time} onChange={(v: string) => setForm({ ...form, to_time: v })} />
      </div>}
      {form.od_mode === "time" && <div style={{ fontSize: 11, color: "var(--faint)", marginTop: 4 }}>These duty hours count as time worked. Come to the office for the rest of the day and punch IN and OUT: late / early is waived for the duty hours, and the day is Present when office + duty hours complete your shift (otherwise Half Day).</div>}
      {form.od_mode === "half" && <div style={{ marginTop: 13 }}>
        <Field label="Half Day date" icon="calendar" type="date" value={form.half_day_date} onChange={(v: string) => setForm({ ...form, half_day_date: v })} />
        <Select label="Which half are you On Duty?" value={form.half_day_type} onChange={(v: string) => setForm({ ...form, half_day_type: v })} options={["First Half", "Second Half"]} />
        <div style={{ fontSize: 11, color: "var(--faint)", marginTop: 4 }}>Only this one date (within the range above) is a half day. The other half you work from the office: punch IN and OUT as usual and the day counts as Present (late / early rules are waived for the duty half). Without an office punch it stays a Half Day.</div>
      </div>}
      <Field label="Explanation (required)" value={form.explanation} onChange={(v: string) => setForm({ ...form, explanation: v })} placeholder="Where / why (e.g. client site visit)" />
      <ApproverHint text={caps?.my_approvers?.on_duty} />
      <div style={{ marginTop: 16 }}><button className="btn" type="button" disabled={isAnyBusy} onClick={submit}><Ic name="check" /> {isBusy("submit-on-duty") ? "Submitting…" : "Submit request"}</button></div>
    </div>
    <div className="sec-lab">My requests</div>
    {requests.length ? requests.map((r: any) => {
      const kind = statusChipKind(r.jew_od_status);
      return <div className="qrow" key={r.name}>
        <div className="qa"><Ic name={kind === "ok" ? "check" : kind === "err" ? "close" : "briefcase"} /></div>
        <div className="qt"><strong>On Duty</strong><span>{fmtDMY(r.from_date)}{r.from_date !== r.to_date ? ` \u2013 ${fmtDMY(r.to_date)}` : ""}{r.half_day ? ` \u00b7 Half day${r.custom_half_day_type ? ` (${r.custom_half_day_type} On Duty)` : ""}` : ""}</span><PendingWith text={r.pending_with} /></div>
        {!/cancel|reject/i.test(String(r.jew_od_status)) && <WaButton busy={wa.waBusy === r.name} onClick={() => wa.openWa(r.name)} />}
        <Chip kind={kind}>{r.jew_od_status}</Chip>
      </div>;
    }) : <div className="empty"><h3>No requests</h3><p>No On Duty requests yet.</p></div>}
    {wa.waShare && <WhatsAppSheet wa={wa.waShare} flash={flash} heading={wa.waShare.title} onClose={() => wa.setWaShare(null)} />}
  </>;
}

// 10 Dec 2026: besides Approve / Reject, the Department Head (and HR for Indore Office) can mark the day(s) of a Leave,
// Late / Early or On Duty request - the same choices as Regularization. The server sends day_options when this user may.
const DAY_CHOICES: Array<[string, string]> = [["Present", "Present"], ["Half Day", "Half day"], ["Absent", "Absent"], ["Late Coming", "Late coming"], ["Early Going", "Early going"]];
function DayChoices({ kind, item, reload, runAction, isBusy, isAnyBusy }: any) {
  if (!item?.day_options) return null;
  const pick = async (decision: string) => {
    await runAction(`day-${decision}-${item.name}`, async () => { await call(API.decideRequestDay, { kind, name: item.name, decision, remarks: "" }); await reload(); }, { successTitle: "Updated", successMessage: "Request updated.", errorTitle: "Update failed" });
  };
  return <div style={{ marginTop: 10 }}>
    <div style={{ fontSize: 11, color: "var(--faint)", marginBottom: 6 }}>Or mark the day as</div>
    <div style={{ display: "flex", gap: 9, flexWrap: "wrap" }}>
      {DAY_CHOICES.map(([value, label]) => <button key={value} className="btn ghost sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => pick(value)}>{isBusy(`day-${value}-${item.name}`) ? "…" : label}</button>)}
    </div>
  </div>;
}

function OnDutyApproval({ requests, flash, reload }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const decide = async (r: any, action: string) => {
    let remarks = "";
    if (action === "Rejected") {
      remarks = window.prompt("Reject reason") || "";
      if (!remarks.trim()) { flash("Reject Reason required", "Reject Reason required."); return; }
    }
    await runAction(`${action}-${r.name}`, async () => { await call(API.decideOnDuty, { name: r.name, action, remarks }); await reload(); }, { successTitle: "Updated", successMessage: "On Duty request updated.", errorTitle: "Update failed" });
  };
  return <>
    {requests.length ? requests.map((r: any) => (
      <div className="card" style={{ marginBottom: 11 }} key={r.name}>
        <div style={{ display: "flex", alignItems: "center", gap: 11 }}>
          <div className="qa" style={{ width: 38, height: 38, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center" }}><Ic name="briefcase" style={{ width: 17, height: 17 }} /></div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <strong style={{ fontSize: 13 }}>{r.employee_name || r.employee}</strong>
            <div style={{ fontSize: 11, color: "var(--faint)" }}>{fmtDMY(r.from_date)}{r.from_date !== r.to_date ? ` \u2013 ${fmtDMY(r.to_date)}` : ""} \u00b7 {r.explanation || "-"}</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 9, marginTop: 12, flexWrap: "wrap" }}>
          <button className="btn ok sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Approved")}>{isBusy(`Approved-${r.name}`) ? "…" : "Approve"}</button>
          <button className="btn danger sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Rejected")}>Reject</button>
        </div>
        {r.dh_day_decision && <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 8 }}>Dept Head chose: <b>{r.dh_day_decision}</b></div>}
        <DayChoices kind="on_duty" item={r} reload={reload} runAction={runAction} isBusy={isBusy} isAnyBusy={isAnyBusy} />
      </div>
    )) : <div className="empty"><h3>All clear</h3><p>No pending On Duty requests.</p></div>}
  </>;
}

const MISSING_PUNCH_STATUS_LABEL: Record<string, string> = {
  "Missing Mark In": "Check-In Approved",
  "Missing Mark Out": "Check-Out Approved",
  "Missing Mark In & Out": "Check-In & Out Approved",
};
function regularizationStatusLabel(issueType: string, status: string): string {
  if (status === "Approved as Present" && MISSING_PUNCH_STATUS_LABEL[issueType]) return MISSING_PUNCH_STATUS_LABEL[issueType];
  return status;
}

function RegularizationRequest({ data, flash, reload, caps }: any) {
  const [form, setForm] = useState({ attendance_date: localToday(), issue_type: "Missing Mark Out", reason: "" });
  const [expanded, setExpanded] = useState<string | null>(null);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const needs: any[] = data.needs_reason || [];
  const sendReason = async (r: any) => {
    const text = String(reasons[r.name] ?? "").trim();
    if (text.length < 3) { flash("Reason required", "Please write the reason."); return; }
    const ok = await runAction(`reason-${r.name}`, async () => { await call(API.addRegularizationReason, { name: r.name, reason: text }); await reload(); return true; },
      { successTitle: "Reason sent", successMessage: "HR and your Department Head can now see your reason.", errorTitle: "Could not send" });
    if (ok) setReasons((m) => ({ ...m, [r.name]: "" }));
  };
  const submit = async () => {
    if (!form.attendance_date || !form.reason) { flash("Required fields", "Date and reason are required."); return; }
    const result = await runAction("submit-regularization", async () => {
      const response = await call(API.requestAttendanceRegularization, form);
      await reload();
      return response;
    }, { successTitle: "Request submitted", successMessage: "HR has been notified.", errorTitle: "Request failed" });
    if (result) setForm({ attendance_date: localToday(), issue_type: "Missing Mark Out", reason: "" });
  };
  const requests = data.regularizations || [];
  return <>
    {needs.length > 0 && <>
      <div className="sec-lab" style={{ marginTop: 0 }}>Reason needed <span className="num" style={{ color: "var(--faint)" }}>{needs.filter((r: any) => !r.employee_reason).length}</span></div>
      {needs.map((r: any) => (
        <div className="card" key={r.name} style={{ marginBottom: 11 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10, justifyContent: "space-between" }}>
            <div><strong style={{ fontSize: 13.5 }}>{r.issue_type}</strong><div style={{ fontSize: 11.5, color: "var(--faint)" }}>{fmtDMY(r.attendance_date)}{r.in_time ? ` · IN ${String(r.in_time).slice(11, 16)}` : ""}{r.out_time ? ` · OUT ${String(r.out_time).slice(11, 16)}` : ""}</div></div>
            <Chip kind={r.employee_reason ? "info" : "pend"}>{r.employee_reason ? "Reason sent" : "Write reason"}</Chip>
          </div>
          {r.employee_reason && <div style={{ fontSize: 12.5, marginTop: 8 }}><strong>Your reason:</strong> {r.employee_reason}</div>}
          <PendingWith text={r.pending_with} />
          <Field label={r.employee_reason ? "Change reason" : "Reason (required)"} value={reasons[r.name] ?? ""} onChange={(v: string) => setReasons((m) => ({ ...m, [r.name]: v }))} placeholder="Why did this happen? (e.g. forgot to punch out, phone battery)" />
          <button className="btn ghost mt" type="button" disabled={isAnyBusy} onClick={() => sendReason(r)}><Ic name="check" /> {isBusy(`reason-${r.name}`) ? "Sending…" : "Send reason"}</button>
        </div>
      ))}
    </>}
    <div className="card">
      <Select label="Regularization type" value={form.issue_type} onChange={(v: string) => setForm({ ...form, issue_type: v })} options={["Missing Mark In", "Missing Mark Out", "Missing Mark In & Out", "Missing Mark In (Half Day)", "Missing Mark Out (Half Day)", "Late Coming Check-in", "Early Going Check-out"]} />
      <div style={{ marginTop: 13 }}><Field label="Date" icon="calendar" type="date" value={form.attendance_date} onChange={(v: string) => setForm({ ...form, attendance_date: v })} /></div>
      <Field label="Reason (required)" value={form.reason} onChange={(v: string) => setForm({ ...form, reason: v })} placeholder="Explain the reason for HR" />
      <ApproverHint text={caps?.my_approvers?.regularization} />
      <div style={{ marginTop: 16 }}><button className="btn" type="button" disabled={isAnyBusy} onClick={submit}><Ic name="check" /> {isBusy("submit-regularization") ? "Submitting…" : "Submit request"}</button></div>
    </div>
    <div className="sec-lab">My requests</div>
    {requests.length ? requests.map((r: any) => {
      const kind = statusChipKind(r.status);
      const isOpen = expanded === r.name;
      return <div key={r.name}>
        <div className="qrow" role="button" tabIndex={0} style={{ cursor: "pointer" }} onClick={() => setExpanded(isOpen ? null : r.name)}>
          <div className="qa"><Ic name={kind === "ok" ? "check" : kind === "err" ? "close" : "clock"} /></div>
          <div className="qt"><strong>{r.issue_type}</strong><span>{fmtDMY(r.attendance_date)}</span><PendingWith text={r.pending_with} /></div>
          <Chip kind={kind}>{regularizationStatusLabel(r.issue_type, r.status)}</Chip>
        </div>
        {isOpen && <div className="card" style={{ marginTop: -4, marginBottom: 11, fontSize: 12.5 }}>
          <div><strong>Date:</strong> {fmtDMY(r.attendance_date)}</div>
          <div style={{ marginTop: 6 }}><strong>Issue:</strong> {r.issue_type}</div>
          {r.in_time && <div style={{ marginTop: 6 }}><strong>In time:</strong> {r.in_time}</div>}
          {r.out_time && <div style={{ marginTop: 6 }}><strong>Out time:</strong> {r.out_time}</div>}
          <div style={{ marginTop: 6 }}><strong>{r.status === "Pending" ? "Your reason:" : "HR remarks:"}</strong> {r.remarks || "—"}</div>
        </div>}
      </div>;
    }) : <div className="empty"><h3>No requests</h3><p>No attendance regularization requests yet.</p></div>}
  </>;
}

function Admin({ open, caps, data }: any) {
  const onLeave = data?.onLeave || [];
  const onLeaveCount = data?.onLeaveCount ?? onLeave.length;
  return <>
    <div className="sec-lab">On leave today <span className="num" style={{ color: "var(--faint)" }}>{onLeaveCount}</span></div>
    {onLeave.length ? <div className="list card" style={{ padding: "4px 15px" }}>
      {onLeave.map((e: any, i: number) => (
        <div className="row" key={e.employee || i}>
          <div className="qa" style={{ width: 36, height: 36, borderRadius: 11, background: "var(--pend-bg)", color: "var(--pend)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 12, flex: "0 0 auto" }}>{empInitials(e.employee_name)}</div>
          <div className="mid"><strong>{e.employee_name}</strong><span>{[e.department, e.leave_type].filter(Boolean).join(" · ")}{e.half_day ? " · ½ day" : ""}</span></div>
          <Chip kind="pend">{fmtDMY(e.from_date)}{e.to_date && e.to_date !== e.from_date ? ` – ${fmtDMY(e.to_date)}` : ""}</Chip>
        </div>
      ))}
    </div> : <div className="empty"><h3>Nobody on leave</h3><p>No approved leave for today.</p></div>}
    <div className="sec-lab">Admin modules</div>
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      {caps.can_approve_leave && <Mod icon="check" title="Leave approval" sub="Approve or reject requests" onClick={() => open("leaveApproval")} />}
      {caps.can_approve_late_early && <Mod icon="check" cyan title="Late/Early approval" sub="Approve or reject requests" onClick={() => open("lateEarlyApproval")} />}
      {caps.can_approve_late_early_hr && <Mod icon="check" cyan title="Late/Early — HR approval" sub="Final sign-off after Dept Head" onClick={() => open("lateEarlyApprovalHr")} />}
      {caps.can_approve_on_duty && <Mod icon="briefcase" title="On Duty approval" sub="Approve or reject requests" onClick={() => open("onDutyApproval")} />}
      {caps.can_decide_cancellations && <Mod icon="close" title="Cancellations" sub="Approve/reject cancellation requests" onClick={() => open("cancellationApproval")} />}
      {caps.can_view_admin && (caps.can_register_face || !caps.is_attendance_viewer) && <Mod icon="users" cyan title="Employees" sub="Face / location status" onClick={() => open("employees")} />}
      {caps.can_view_admin && <Mod icon="calendar" title="Attendance calendar" sub="Employee-wise day view" onClick={() => open("history")} />}
      {caps.is_attendance_viewer && <Mod icon="briefcase" cyan title="Staff requests" sub="Leave, On Duty, regularization, late / early" onClick={() => open("staffRequests")} />}
      {caps.can_view_my_decisions && <Mod icon="check" cyan title="My decisions" sub="Monthly summary of what you approved / marked" onClick={() => open("myDecisions")} />}
      {caps.can_cancel_team_leave && <Mod icon="leaf" title="Staff leaves" sub="See your staff's leave, cancel if needed" onClick={() => open("teamLeaves")} />}
      {caps.can_view_approvers && <Mod icon="check" title="Approvers" sub="MD, HR & Department Heads" onClick={() => open("approvers")} />}
      {caps.can_register_face && <Mod icon="camera" title="Face register" sub="Enroll employee templates" onClick={() => open("face")} />}
      {caps.can_approve_face && <Mod icon="check" cyan title="Face approvals" sub="Approve employees' face photos" onClick={() => open("faceApproval")} />}
      {caps.can_approve_phone && <Mod icon="check" cyan title="Phone approvals" sub="Approve new phones for attendance" onClick={() => open("phoneApproval")} />}
      {caps.can_manage_locations && <Mod icon="pin" cyan title="Locations / geofence" sub="Assign work sites" onClick={() => open("location")} />}
      {caps.can_manage_leave_policy && <Mod icon="leaf" title="Leave policy" sub="Configure leave types" onClick={() => open("leavePolicy")} />}
      {caps.can_manage_shift_policy && <Mod icon="clock" cyan title="Shift policy" sub="Late / early / short rules" onClick={() => open("shiftPolicy")} />}
      {caps.can_manage_regularization && <Mod icon="refresh" title="Regularization" sub="Resolve pending cases" onClick={() => open("regularization")} />}
    </div>
  </>;
}

function FaceAdmin({ employees, flash, selectedEmployee, onCameraActiveChange }: any) {
  const [employee, setEmployee] = useState(selectedEmployee || "");
  const [image, setImage] = useState("");
  const [live, setLive] = useState<{ token: string; frames: string[] } | null>(null);
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  useEffect(() => { if (selectedEmployee) setEmployee(selectedEmployee); }, [selectedEmployee]);
  const selected = (employees || []).find((item: any) => item.name === employee);
  const save = async () => {
    if (!employee || !image) { flash("Required fields", "Select employee and capture face before saving."); return; }
    await runAction("save-face", async () => { await call(API.registerEmployeeFace, { employee, face_image: image, ...(live ? { liveness_challenge: live.token, liveness_frames: live.frames } : {}) }); setImage(""); setLive(null); }, { successTitle: "Face registered", successMessage: "Server template saved for employee.", errorTitle: "Face failed" });
  };
  return <>
    <Select label="Select employee" icon="user" value={employee} onChange={(value: string) => { setEmployee(value); setImage(""); setLive(null); window.dispatchEvent(new Event("jew-hrms-stop-camera")); }} options={(employees || []).map((e: any) => ({ value: e.name, label: e.label || e.employee_name || e.name, description: e.description || e.name }))} />
    {selected && <div className="qrow" style={{ marginTop: 12 }}><div className="qa"><Ic name="user" /></div><div className="qt"><strong>{selected.employee_name || selected.name}</strong><span>{selected.name} · {selected.face_registered ? "Registered" : "Not registered"}</span></div></div>}
    <div className="mt"><LiveCamera image={image} onCapture={(value: string) => { setImage(value); if (!value) setLive(null); }} flash={flash} disabled={!employee} disabledMessage="Please select employee first." onActiveChange={onCameraActiveChange} liveEmployee={employee} onLive={setLive} /></div>
    <button className="btn mt" type="button" disabled={isAnyBusy || !employee || !image} onClick={save}><Ic name="check" /> {isBusy("save-face") ? "Saving…" : "Save face template"}</button>
    {!(employees || []).length && <div className="empty"><h3>No employees loaded</h3><p>Open this screen from Admin after the employee list loads.</p></div>}
  </>;
}

// The server puts window.JEW_LIVENESS_ACTIVE = true into the page ONLY for a site whose site_config has
// jew_hrms_liveness_mode = "active". Every other site (e.g. the live jewipl HRMS) never sees any of the
// live-scan code paths and behaves exactly like the app did before the live scan existed.
const isLiveScanSite = (): boolean => typeof window !== "undefined" && (window as any).JEW_LIVENESS_ACTIVE === true;

const REG_LIVE_PROMPTS: Record<string, string> = {
  turn_left: "Turn your head a little to your LEFT and hold",
  turn_right: "Turn your head a little to your RIGHT and hold",
  blink: "Blink your eyes now",
};
const regSleepMs = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));
const regGrabFrame = (video: HTMLVideoElement, maxSide: number, quality: number): string | null => {
  if (!video.videoWidth || !video.videoHeight) return null;
  const scale = Math.min(1, maxSide / Math.max(video.videoWidth, video.videoHeight));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(video.videoWidth * scale); canvas.height = Math.round(video.videoHeight * scale);
  canvas.getContext("2d")?.drawImage(video, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", quality);
};

const liveFilmScan = async (getVideo: () => HTMLVideoElement | null, steps: string[], setText: (text: string) => void, matchSide: number): Promise<string[]> => {
  // Longer windows so a normal person can react (2.8s per action), a visible countdown, and DENSE sampling
  // (~80ms) only while a blink is asked - a blink is over in ~150ms and falls between sparse frames. Turns,
  // the straight-ahead start/end need far fewer frames (250ms), which keeps the upload and the server work small.
  const frames: string[] = [];
  const phase = async (label: string, ms: number, gapMs: number, side: number, quality: number) => {
    const end = Date.now() + ms;
    let shown = "";
    while (Date.now() < end) {
      const video = getVideo();
      if (!video) throw new Error("Camera stopped. Please try again.");
      const started = Date.now();
      const frame = regGrabFrame(video, side, quality);
      if (frame && frames.length < 85) frames.push(frame);
      const text = label + " (" + Math.max(1, Math.ceil((end - Date.now()) / 1000)) + ")";
      if (text !== shown) { setText(text); shown = text; }
      await regSleepMs(Math.max(5, gapMs - (Date.now() - started)));
    }
  };
  // 2026-11-12 (user: "instructions change too fast, add 2-3 s so people can read and then do it"): 1.8 s straight, 3.4 s per action, 1.8 s closing straight. The closing "look straight" stays 1.0 s -
  // people need that time to bring the head back, and cutting it caused "no final frontal frame" failures.
  await phase("Look straight at the camera", 1800, 300, matchSide, 0.8);
  for (const step of steps) {
    const blink = step === "blink";
    await phase(REG_LIVE_PROMPTS[step] || "Follow the instruction", 3400, blink ? 70 : 230, 320, blink ? 0.6 : 0.65);
  }
  await phase("Look straight again", 1800, 300, 320, 0.65);
  return frames;
};

// ---- Guided live face check with Google MediaPipe Face Landmarker (free, Apache-2.0, runs on the phone) ----
// The model + wasm are served from our own server (frontend/public/mediapipe), loaded only for people with the live check.
// The phone WATCHES the face and films each step at the moment it happens (blink: the frames around the blink; turn: while
// the head is turned), tagging every frame with its step: {f: jpeg, p: phase} (0 = straight, 1..n = steps, n+1 = straight
// again). The SERVER still decides from the pictures (dlib eye-aspect-ratio / head turn) - the phone only guides.
const MP_BASE = `${import.meta.env.BASE_URL}mediapipe`;
let mpLandmarker: Promise<any> | null = null;
const loadFaceLandmarker = (): Promise<any> => {
  if (!mpLandmarker) {
    mpLandmarker = (async () => {
      const { FaceLandmarker, FilesetResolver } = await import("@mediapipe/tasks-vision");
      const fileset = await FilesetResolver.forVisionTasks(MP_BASE);
      const make = (delegate: "GPU" | "CPU") => FaceLandmarker.createFromOptions(fileset, {
        baseOptions: { modelAssetPath: `${MP_BASE}/face_landmarker.task`, delegate },
        runningMode: "VIDEO", numFaces: 2, outputFaceBlendshapes: true,
      });
      try { return await make("GPU"); } catch { return await make("CPU"); }
    })();
    mpLandmarker.catch(() => { mpLandmarker = null; });   // a failed load is retried next time
  }
  return mpLandmarker;
};
const withTimeout = <T,>(p: Promise<T>, ms: number): Promise<T | null> =>
  Promise.race([p.catch(() => null), new Promise<null>((resolve) => window.setTimeout(() => resolve(null), ms))]);
const GUIDE_PROMPTS: Record<string, string> = {
  turn_left: "Turn your head slowly to your LEFT",
  turn_right: "Turn your head slowly to your RIGHT",
  blink: "Look straight and BLINK your eyes once",
};
type LiveFrame = { f: string; p: number; cue?: string };
// 10 Dec 2026 blink signal: keep the eyes open for a random time chosen by the server, then blink right after "BLINK NOW"
const CUE_WAIT = "Keep your eyes open and wait for the signal";
const CUE_NOW = "BLINK NOW";
const CUE_EARLY = "Too early - keep your eyes open and wait for the signal";
// 7 Dec 2026 "smart blink" trial (server flag status.live_scan_smart / challenge.smart, only for the employees HR lists):
// texts shown by the phone instead of sending a scan the server would surely reject
const SMART_NO_FACE = "Face not seen clearly. Keep your face inside the frame, in good light, and try again.";
const SMART_SLOW_NET = "Internet is slow. Please check your connection and try again.";
const SMART_HINT_1 = "Blink not seen. Close both eyes fully once, then open them";
const SMART_HINT_2 = "Hold the phone at eye level and blink once";
const SMART_RETRY = "Let's try once more - blink once when asked";
// server live-scan failures where one automatic fresh scan usually passes (blink missed, face lost, token expired)
const SMART_RETRY_RE = /blink was not seen|could not keep track of your face|face changed during the scan|look straight at the camera|live-scan session expired|face check is still loading/i;
// 10 Dec 2026: attendance needs the guided scan (server challenge.guided_required) - no silent fallback to the plain film scan
const FACE_CHECK_LOADING = "The face check is still loading. Check your internet and tap again.";
const FACE_CHECK_LOADING_SHORT = "Loading face check…";

// 5 Dec 2026 - screen colour check: the screen glows the colours the server picked (random order, sent with the
// one-time challenge). A real face in front of the phone picks up that light; a video on another phone / laptop
// does not. Frames are tagged {f, c: colour index}; the SERVER measures the face colour and decides.
const flashScan = async (getVideo: () => HTMLVideoElement | null, colors: string[]): Promise<{ f: string; c: number }[]> => {
  const out: { f: string; c: number }[] = [];
  const cover = document.createElement("div");
  cover.style.cssText = "position:fixed;inset:0;z-index:2147483647;display:flex;align-items:flex-end;justify-content:center;padding:0 24px 18vh;text-align:center;font:600 18px system-ui,sans-serif;color:#fff;text-shadow:0 1px 3px #000";
  const label = document.createElement("div");
  label.textContent = "Keep your face in front of the phone and hold still";
  cover.appendChild(label);
  document.body.appendChild(cover);
  try {
    for (let i = 0; i < colors.length; i += 1) {
      cover.style.background = colors[i];
      await regSleepMs(330);
      for (let k = 0; k < 2; k += 1) {
        const v = getVideo();
        if (!v) throw new Error("Camera stopped. Please try again.");
        const f = regGrabFrame(v, 400, 0.8);
        if (f) out.push({ f, c: i });
        await regSleepMs(110);
      }
    }
  } finally { cover.remove(); }
  return out;
};

const guidedLiveScan = async (getVideo: () => HTMLVideoElement | null, steps: string[], setText: (text: string) => void, matchSide: number, smart = false,
                              cue?: { cues?: number[]; windowMs?: number }, loadMs = 12000): Promise<LiveFrame[] | null> => {
  let blinkNo = 0;
  setText(FACE_CHECK_LOADING_SHORT);
  const lm = await withTimeout(loadFaceLandmarker(), loadMs);
  if (!lm) return null;   // MediaPipe not available on this phone / not loaded in time: the caller uses the timed scan
  const vid = () => { const v = getVideo(); if (!v) throw new Error("Camera stopped. Please try again."); return v; };
  const frames: LiveFrame[] = [];
  const grab = (p: number, side: number, q: number) => { const f = regGrabFrame(vid(), side, q); if (f && frames.length < 85) frames.push({ f, p }); return f; };
  const TICK = 66;
  let lastTs = 0;
  const read = (video: HTMLVideoElement | HTMLCanvasElement): { faces: number; yaw: number; bl: number; br: number } => {
    let ts = performance.now(); if (ts <= lastTs) ts = lastTs + 1; lastTs = ts;
    const r = lm.detectForVideo(video, ts);
    const faces = r?.faceLandmarks?.length || 0;
    if (faces !== 1) return { faces, yaw: 0.5, bl: 0, br: 0 };
    const pts = r.faceLandmarks[0];
    let minX = 1, maxX = 0;
    for (const pt of pts) { if (pt.x < minX) minX = pt.x; if (pt.x > maxX) maxX = pt.x; }
    // nose tip (landmark 1) between the face edges, in the RAW camera picture: 0.5 = straight, turning to the person's
    // LEFT raises it - the same measure the server takes with dlib
    const yaw = maxX - minX > 0.02 ? (pts[1].x - minX) / (maxX - minX) : 0.5;
    const cats = r.faceBlendshapes?.[0]?.categories || [];
    const score = (n: string) => cats.find((c: any) => c.categoryName === n)?.score ?? 0;
    return { faces: 1, yaw, bl: score("eyeBlinkLeft"), br: score("eyeBlinkRight") };
  };
  const faceHint = (faces: number) => setText(faces > 1 ? "Only ONE face should be in the frame" : "Bring your face inside the frame");

  // 0) look straight: 3 steady frontal frames with open eyes (speed: was 4 frames 220 ms apart)
  setText("Look straight at the camera");
  const yaws: number[] = [];
  // smart: this person's own blink score with the eyes OPEN (people who look down at the phone / wear glasses never get
  // below the fixed 0.3 / 0.45 limits, so the phone never saw "open" and never caught their blink)
  const openLv: number[] = [];
  const straightMs = smart ? 12000 : 7000, openMax = smart ? 0.55 : 0.45;
  let t = Date.now(), lastGrab = 0;
  while (Date.now() - t < straightMs && yaws.length < 3) {
    const m = read(vid());
    if (m.faces !== 1) faceHint(m.faces);
    else if (Math.abs(m.yaw - 0.5) > 0.12) setText("Look straight at the camera");
    else if (Math.max(m.bl, m.br) < openMax && Date.now() - lastGrab > 150) { grab(0, matchSide, 0.8); yaws.push(m.yaw); openLv.push((m.bl + m.br) / 2); lastGrab = Date.now(); setText("Hold still…"); }
    await regSleepMs(TICK);
  }
  // smart: no face at all in 12 s - the server would reject it (face_not_steady) and count a failure; say so here instead
  if (smart && !yaws.length) throw new Error(SMART_NO_FACE);
  while (frames.length < 3) { grab(0, matchSide, 0.8); await regSleepMs(200); }
  const sorted = [...yaws].sort((a, b) => a - b);
  const base = sorted.length ? sorted[Math.floor(sorted.length / 2)] : 0.5;

  for (let k = 0; k < steps.length; k += 1) {
    const step = steps[k], p = k + 1;
    if (step === "blink") {
      // keep the last ~10 frames (~0.4 s, fewer pictures to upload and check), filmed as fast as the phone can (a blink lasts ~150 ms: the old 66 ms sleep often caught
      // only one half-closed frame and the server then missed the blink); when MediaPipe sees open -> both eyes closed ->
      // open again (short), those frames hold the blink
      // 5 Dec 2026: the picture is taken FIRST and MediaPipe checks THAT picture, so the frame in which the phone saw the eyes
      // closed is exactly the frame the server gets (before, the photo was taken after the check, when the eyes had often
      // opened again - the server then saw no blink). Frames stay as canvases (no JPEG per frame) and are encoded at the end,
      // so the loop also runs faster and catches more of the short blink.
      const ring: HTMLCanvasElement[] = [], spare: HTMLCanvasElement[] = [];
      const snap = (v: HTMLVideoElement): HTMLCanvasElement | null => {
        if (!v.videoWidth || !v.videoHeight) return null;
        const scale = Math.min(1, 400 / Math.max(v.videoWidth, v.videoHeight));
        const c = spare.pop() || document.createElement("canvas");
        c.width = Math.round(v.videoWidth * scale); c.height = Math.round(v.videoHeight * scale);
        c.getContext("2d")?.drawImage(v, 0, 0, c.width, c.height);
        return c;
      };
      let state: "wait" | "open" | "closed" = "wait", closedAt = 0, done = false;
      // smart (7 Dec 2026 trial): "closed" / "open" measured against THIS person's open-eye level, a little more head
      // tolerance (the server allows 0.10), 12 s with a clearer hint after 5 s and 9 s, and if the phone still did not
      // catch it the frames around the strongest eye-close are sent (not the last 10, which usually hold no blink).
      // The phone only decides WHEN to send - the server's blink check is unchanged.
      const lv = openLv.length ? [...openLv].sort((a, b) => a - b)[Math.floor(openLv.length / 2)] : 0.1;
      const clamp = (x: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, x));
      const closeAvg = clamp(lv + 0.25, 0.38, 0.7), closeMin = clamp(lv + 0.15, 0.28, 0.6), openMaxB = Math.max(0.3, lv + 0.12);
      const yawTol = smart ? 0.1 : 0.08;
      const isClosed = (m: { bl: number; br: number }) => (smart ? (m.bl + m.br) / 2 >= closeAvg && Math.min(m.bl, m.br) >= closeMin : m.bl > 0.5 && m.br > 0.5);
      const isOpen = (m: { bl: number; br: number }) => (smart ? Math.max(m.bl, m.br) <= openMaxB : m.bl < 0.3 && m.br < 0.3);
      // 10 Dec 2026 BLINK SIGNAL (server sends a random wait per blink step): eyes open until "BLINK NOW", then blink within the
      // window. A blink before the signal restarts the wait once; a second one ends the attempt ("early"). No blink at all
      // after two signals ends it too ("late"). The server counts both as failures (lock-out + mail to Dept Head / HR).
      const cueList = cue?.cues || [];
      const myCue = cueList.length ? cueList[Math.min(blinkNo, cueList.length - 1)] : 0;
      blinkNo += 1;
      const winMs = cue?.windowMs || 2500;
      let early = 0;
      const waitSignal = async (ms: number): Promise<boolean> => {
        setText(CUE_WAIT);
        let tW = Date.now(), wasClosed = false;
        while (Date.now() - tW < ms) {
          const m = read(vid());
          if (m.faces !== 1) faceHint(m.faces);
          else {
            const cl = isClosed(m);
            if (cl && !wasClosed) { early += 1; if (early >= 2) return false; setText(CUE_EARLY); tW = Date.now(); }
            wasClosed = cl;
          }
          await regSleepMs(30);
        }
        try { (navigator as any).vibrate?.(80); } catch { /* not every phone vibrates */ }
        return true;
      };
      let prompt = myCue ? CUE_NOW : GUIDE_PROMPTS.blink;
      const keep = new Set<HTMLCanvasElement>();
      let peak = -1, bestPre: HTMLCanvasElement[] = [], bestPost: HTMLCanvasElement[] = [], faceSeen = 0, loops = 0;
      let cueFail = "";
      for (let round = 0; round < (myCue ? 2 : 1) && !done; round += 1) {
        if (myCue) {
          if (!(await waitSignal(round === 0 ? myCue : Math.max(800, Math.round(myCue * 0.6))))) { cueFail = "early"; break; }
          // only what happens AFTER the signal counts
          for (const old of ring) spare.push(old);
          ring.length = 0; keep.clear(); peak = -1; bestPre = []; bestPost = []; state = "wait";
        }
        const t1 = Date.now();
        const limit = myCue ? winMs : (smart ? 12000 : 8000);
        setText(prompt);
        while (Date.now() - t1 < limit && !done) {
          if (smart && !myCue) {
            const want = Date.now() - t1 > 9000 ? SMART_HINT_2 : Date.now() - t1 > 5000 ? SMART_HINT_1 : GUIDE_PROMPTS.blink;
            if (want !== prompt) { prompt = want; setText(prompt); }
          }
          const v = vid();
          const c = snap(v);
          if (!c) { await regSleepMs(8); continue; }
          const m = read(c);
          ring.push(c);
          if (ring.length > 10) { const old = ring.shift() as HTMLCanvasElement; if (!keep.has(old)) spare.push(old); }
          loops += 1;
          if (m.faces !== 1) { faceHint(m.faces); state = "wait"; }
          else {
            const frontal = Math.abs(m.yaw - base) < yawTol;
            const closed = isClosed(m);
            const open = isOpen(m);
            if (smart) {
              faceSeen += 1;
              const s = (m.bl + m.br) / 2;
              if (frontal && s > peak + 0.02) {
                for (const k of bestPre) keep.delete(k);
                for (const k of bestPost) keep.delete(k);
                peak = s; bestPre = ring.slice(-6); bestPost = [];
                for (const k of bestPre) keep.add(k);
              } else if (bestPre.length && bestPre.length + bestPost.length < 10) { bestPost.push(c); keep.add(c); }
            }
            if (!frontal) { setText("Look straight at the camera, then blink"); state = "wait"; }
            else if (state !== "closed" && open) { if (state === "wait") setText(prompt); state = "open"; }
            else if (state === "open" && closed) { state = "closed"; closedAt = Date.now(); }
            else if (state === "closed" && open) { if (Date.now() - closedAt < 700) done = true; else state = "open"; }
          }
          await regSleepMs(8);
        }
      }
      if (cueFail) { frames.push({ f: "", p, cue: cueFail }); return frames; }
      let sendRing = ring;
      if (smart && !done) {
        // hardly any face in the whole blink step: the server would reject it - say so on the phone instead
        if (faceSeen < Math.max(3, loops * 0.4)) throw new Error(SMART_NO_FACE);
        if (peak >= lv + 0.12 && bestPre.length + bestPost.length >= 8) sendRing = [...bestPre, ...bestPost];
      }
      // signal given twice and the eyes never even started to close after it: no blink at the signal
      if (myCue && !done && !(smart && peak >= lv + 0.12)) { frames.push({ f: "", p, cue: "late" }); return frames; }
      for (const c of sendRing) if (frames.length < 85) frames.push({ f: c.toDataURL("image/jpeg", 0.6), p });
      if (done) { setText("Blink ✓"); for (let i = 0; i < 2; i += 1) { await regSleepMs(45); grab(p, 400, 0.6); } }
      // not seen: the frames still go to the server, which decides
    } else {
      const want = step === "turn_left" ? 1 : -1;
      setText(GUIDE_PROMPTS[step] || "Follow the instruction");
      let held = 0, lastG = 0, done = false;
      const t1 = Date.now();
      while (Date.now() - t1 < 8000 && !done) {
        const m = read(vid());
        if (m.faces !== 1) { faceHint(m.faces); held = 0; }
        else if ((m.yaw - base) * want >= 0.14) { held += 1; grab(p, 320, 0.65); setText("Hold…"); if (held >= 4) done = true; }
        else { held = 0; if (Date.now() - lastG > 230) { grab(p, 320, 0.65); lastG = Date.now(); } }
        await regSleepMs(TICK);
      }
      if (done) setText("Turn ✓");
    }
  }

  // n+1) straight again (the server compares this face with the first one). After a blink the face is already frontal and
  // the server can also use the open-eyed frames right after the blink, so a short look is enough (speed: was 4 frames
  // 200 ms apart, up to 6 s); after a head turn the person must come back to the front first.
  setText("Now look straight at the camera again");
  const pEnd = steps.length + 1;
  const afterBlink = steps[steps.length - 1] === "blink";
  const need = afterBlink ? 2 : 4, gap = afterBlink ? 110 : 200, maxWait = afterBlink ? 2500 : 6000;
  // smart: a bigger last picture (the server matches it with the first one - small 320 px frames caused "face changed")
  const endSide = smart ? 400 : 320;
  let got = 0, lastE = 0;
  t = Date.now();
  while (Date.now() - t < maxWait && got < need) {
    const m = read(vid());
    if (m.faces === 1 && Math.abs(m.yaw - base) < 0.06 && Date.now() - lastE > gap) { grab(pEnd, endSide, 0.7); got += 1; lastE = Date.now(); }
    await regSleepMs(afterBlink ? 30 : TICK);
  }
  if (got < 2) for (let i = got; i < 2; i += 1) { grab(pEnd, endSide, 0.7); await regSleepMs(120); }
  return frames;
};

function LiveCamera({ image, onCapture, flash, disabled = false, disabledMessage = "Please select employee first.", onActiveChange, liveEmployee, onLive }: any) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const [active, setActive] = useState(false);
  const [starting, setStarting] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [statusText, setStatusText] = useState("Camera ready");
  const setCameraActive = (value: boolean) => { setActive(value); onActiveChange?.(value); };
  const stop = () => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
    setStarting(false); setCameraActive(false);
  };
  useEffect(() => {
    const stopFromApp = () => stop();
    window.addEventListener("jew-hrms-stop-camera", stopFromApp);
    return () => { window.removeEventListener("jew-hrms-stop-camera", stopFromApp); stop(); };
  }, []);
  const start = async () => {
    if (disabled) { flash("Employee required", disabledMessage); return; }
    if (!navigator.mediaDevices?.getUserMedia) { flash("Camera failed", "Camera is not available on this device."); return; }
    setStarting(true); setStatusText("Starting camera…");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user", width: { ideal: 720 }, height: { ideal: 720 } }, audio: false });
      streamRef.current = stream; setCameraActive(true);
      await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
      const video = videoRef.current;
      if (!video) throw new Error("camera_video_not_ready");
      video.srcObject = stream; video.muted = true; video.playsInline = true;
      await new Promise<void>((resolve) => { if (video.readyState >= 2) return resolve(); video.onloadedmetadata = () => resolve(); });
      await video.play();
      setStatusText("Keep your face inside the frame");
    } catch (error: any) {
      const name = error?.name || "";
      stop();
      flash("Camera failed", name === "NotAllowedError" || name === "PermissionDeniedError" ? "Camera permission denied. Please allow camera access." : "Camera is not available on this device.");
    } finally { setStarting(false); }
  };
  const capture = async () => {
    const video = videoRef.current; const canvas = canvasRef.current;
    if (!video || !canvas || !streamRef.current || video.videoWidth === 0) { flash("Camera", disabled ? disabledMessage : "Start camera before capturing face."); return; }
    // ACTIVE live scan when the server requires it for face registration on this site. Any failure to ask
    // (or "enabled: false") keeps the normal single-photo capture below, so other sites are unaffected.
    if (liveEmployee && isLiveScanSite()) {
      let challenge: any = null;
      try { challenge = await call(API.livenessStart, { employee: liveEmployee }); } catch { challenge = null; }
      if (challenge?.enabled) {
        if (challenge.locked) { flash("Live scan", challenge.message || "Too many failed attempts. Please try again later."); return; }
        setScanning(true);
        try {
          const frames = await liveFilmScan(() => (streamRef.current ? videoRef.current : null), challenge.steps || [], setStatusText, 640);
          onLive?.({ token: challenge.token, frames });
          onCapture(frames[0]);
          setStatusText("Live scan captured. Save or retake."); stop();
        } catch (error: any) {
          flash("Live scan", error?.message || "Live scan failed. Please try again.");
          setStatusText("Keep your face inside the frame");
        } finally { setScanning(false); }
        return;
      }
    }
    onLive?.(null);
    canvas.width = video.videoWidth; canvas.height = video.videoHeight;
    canvas.getContext("2d")?.drawImage(video, 0, 0, canvas.width, canvas.height);
    onCapture(canvas.toDataURL("image/jpeg", 0.9));
    setStatusText("Face captured. Save or retake."); stop();
  };
  return (
    <div>
      <div className="facebox" style={{ height: 230 }}>
        <span className="brk b1" /><span className="brk b2" /><span className="brk b3" /><span className="brk b4" />
        {active ? <video ref={videoRef} autoPlay muted playsInline /> : image ? <img src={image} alt="Captured face" /> : <Ic name="camera" />}
        <canvas ref={canvasRef} hidden />
        <div className="scan"><span className={`chip ${active ? "ok" : image ? "pend" : "info"}`}>{active ? statusText : image ? "Face captured" : disabled ? "Select employee first" : "Camera ready"}</span></div>
      </div>
      <div style={{ marginTop: 14, display: "flex", gap: 9 }}>
        <button className="btn ghost" type="button" disabled={starting || disabled} onClick={active ? stop : start}><Ic name="camera" /> {active ? "Stop" : starting ? "…" : "Start"}</button>
        <button className="btn" type="button" disabled={!active || starting || scanning} onClick={capture}><Ic name="check" /> {scanning ? "Scanning…" : "Capture"}</button>
      </div>
      {image && <button className="btn ghost mt" type="button" onClick={() => { onCapture(""); if (!disabled) start(); }}>Retake</button>}
    </div>
  );
}

function LocationAdmin({ data, flash, reload, caps }: any) {
  const [form, setForm] = useState({ location_name: "", latitude: 21.1458, longitude: 79.0882, default_radius_meter: 100 });
  const [mapCenter, setMapCenter] = useState<[number, number]>([21.1458, 79.0882]);
  const [employee, setEmployee] = useState("");
  const [location, setLocation] = useState("");
  const [employeeLocations, setEmployeeLocations] = useState<any[]>([]);
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const employeeOptions = (data.employees || []).map((e: any) => ({ value: e.name, label: e.label || e.employee_name || e.name, description: e.description || e.name }));
  const locationOptions = (data.locations || []).map((l: any) => ({ value: l.name, label: l.location_name || l.name, description: l.name }));
  const loadEmployeeLocations = async (employeeName: string) => {
    setEmployee(employeeName); setEmployeeLocations([]);
    if (!employeeName) return;
    const res = await runAction(`load-locations-${employeeName}`, () => call(API.getEmployeeLocations, { employee: employeeName }), { errorTitle: "Assignments failed" });
    if (res) setEmployeeLocations(res.locations || []);
  };
  const useCurrentLocation = async () => {
    await runAction("use-current-location", async () => {
      if (!navigator.geolocation) throw new Error("Location is not available on this device.");
      const position = await new Promise<GeolocationPosition>((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(resolve, () => reject(new Error("Could not get your location. Please turn on GPS/location and try again.")), { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 });
      });
      const latitude = Number(position.coords.latitude.toFixed(7));
      const longitude = Number(position.coords.longitude.toFixed(7));
      setForm((current) => ({ ...current, latitude, longitude })); setMapCenter([latitude, longitude]);
      return position;
    }, { successTitle: "Location", successMessage: "Current location captured.", errorTitle: "Location failed" });
  };
  const save = async () => {
    if (!form.location_name || form.latitude === null || form.longitude === null || !form.default_radius_meter) { flash("Required fields", "Location name, latitude, longitude and radius are required."); return; }
    await runAction("save-location", async () => { await call(API.saveLocation, form); reload(); }, { successTitle: "Location saved", successMessage: "Geofence updated.", errorTitle: "Location failed" });
  };
  const assign = async () => {
    if (!employee || !location) { flash("Required fields", "Select employee and location before assigning."); return; }
    await runAction("assign-location", async () => {
      const selectedLocation = (data.locations || []).find((item: any) => item.name === location);
      const res = await call(API.assignEmployeeLocation, { employee, location, radius_meter: selectedLocation?.default_radius_meter });
      setEmployeeLocations((current) => [{ assignment: res.assignment, name: selectedLocation?.name || location, location_name: selectedLocation?.location_name || location, radius_meter: Number(selectedLocation?.default_radius_meter || res.radius_meter || 100) }, ...current.filter((item) => item.name !== location && item.location !== location)]);
    }, { successTitle: "Assigned", successMessage: "Location assigned successfully.", errorTitle: "Assign failed" });
  };
  const deleteLocation = async (name: string, label?: string) => {
    if (!window.confirm(`Delete the saved location "${label || name}" for everyone? Staff assigned to it will no longer be able to punch there.`)) return;
    await runAction(`delete-location-${name}`, async () => { await call(API.deleteLocation, { name }); if (location === name) setLocation(""); await reload(); }, { successTitle: "Location deleted", successMessage: "Geofence removed.", errorTitle: "Delete failed" });
  };
  const [staffQuery, setStaffQuery] = useState("");
  const [staffNoLoc, setStaffNoLoc] = useState(false);
  const staff: any[] = data.staffLocations || [];
  const sq = staffQuery.trim().toLowerCase();
  const staffShown = staff.filter((s: any) => (!staffNoLoc || !(s.locations || []).length)
    && (!sq || [s.employee_name, s.employee, s.designation, s.project, s.department, ...(s.locations || []).map((l: any) => l.location_name)].join(" ").toLowerCase().includes(sq)));
  const staffCap = sq ? 300 : 60;
  // confirm boxes are not DOM text, so translate them here (15 Dec 2026)
  const trC = (msg: string) => translateText(getLang(), msg) ?? msg;
  const removeAssignment = async (assignment: string, label?: string, who?: string, only?: boolean) => {
    const ask = trC(`Remove location "${label || "this location"}"${who ? ` from ${who}` : ""}? They will not be able to punch at this location any more.`)
      + (only ? "\n\n" + trC("This is their only location. They cannot mark attendance at all until a new location is assigned.") : "");
    if (!window.confirm(ask)) return;
    await runAction(`remove-assignment-${assignment}`, async () => { await call(API.removeEmployeeLocation, { assignment }); if (employee) { const res = await call(API.getEmployeeLocations, { employee }); setEmployeeLocations(res.locations || []); } await reload(); }, { successTitle: "Assignment removed", successMessage: "Employee location assignment removed.", errorTitle: "Remove failed" });
  };
  // 15 Dec 2026: change the radius of one assigned location (Dept Head: up to the Rules Center limit, default 100 m)
  const [radiusEdit, setRadiusEdit] = useState<{ assignment: string; value: string } | null>(null);
  const saveRadius = async () => {
    if (!radiusEdit) return;
    const radius = Number(radiusEdit.value);
    if (!radiusEdit.value.trim() || !Number.isFinite(radius) || radius < 20) { flash("Check radius", "Radius must be at least 20 m."); return; }
    const assignment = radiusEdit.assignment;
    await runAction(`radius-${assignment}`, async () => {
      await call(API.setEmployeeLocationRadius, { assignment, radius_meter: Math.round(radius) });
      setRadiusEdit(null);
      if (employee) { const res = await call(API.getEmployeeLocations, { employee }); setEmployeeLocations(res.locations || []); }
      await reload();
    }, { successTitle: "Radius changed", successMessage: "The new radius works from the next Mark In / Mark Out.", errorTitle: "Radius not changed" });
  };
  const assignmentButtons = (assignment: string, radius: number, label: string, who: string | undefined, only: boolean) => radiusEdit?.assignment === assignment ? null : <>
    <button className="btn ghost sm" style={{ width: "auto", padding: "0 12px" }} type="button" disabled={isAnyBusy} onClick={() => setRadiusEdit({ assignment, value: String(radius || 100) })}>Radius</button>
    <button className="btn danger sm" style={{ width: "auto", padding: "0 12px" }} type="button" disabled={isAnyBusy} onClick={() => removeAssignment(assignment, label, who, only)}>{isBusy(`remove-assignment-${assignment}`) ? "…" : "Remove"}</button>
  </>;
  const radiusEditor = (assignment: string, indent: number) => radiusEdit?.assignment !== assignment ? null : (
    <div style={{ padding: `8px 0 6px ${indent}px` }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <div className="inp" style={{ flex: 1, margin: 0, minWidth: 0 }}><Ic name="pin" /><input style={{ width: "100%", minWidth: 0 }} type="number" inputMode="numeric" min={20} autoFocus value={radiusEdit.value} onChange={(e) => setRadiusEdit({ assignment, value: e.target.value })} placeholder="Radius (m)" aria-label="Radius (m)" /></div>
        <button className="btn sm" style={{ width: "auto", padding: "0 14px" }} type="button" disabled={isAnyBusy} onClick={saveRadius}>{isBusy(`radius-${assignment}`) ? "…" : "Save"}</button>
        <button className="btn ghost sm" style={{ width: "auto", padding: "0 12px" }} type="button" disabled={isAnyBusy} onClick={() => setRadiusEdit(null)}>Cancel</button>
      </div>
      <div style={{ fontSize: 12, color: "var(--faint)", marginTop: 5 }}>New radius in metres. Smaller = staff must stand closer to the site.</div>
    </div>
  );
  return <>
    {caps?.can_manage_masters && <div className="card" style={{ padding: 0, overflow: "hidden" }}>
      <div className="map-box"><MapContainer center={mapCenter} zoom={13} scrollWheelZoom={false}><MapRecenter center={mapCenter} /><TileLayer attribution="OpenStreetMap" url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" /><PickLocation onPick={(lat, lng) => { setForm({ ...form, latitude: lat, longitude: lng }); setMapCenter([lat, lng]); }} /><Marker position={[form.latitude, form.longitude]} /><Circle center={[form.latitude, form.longitude]} radius={form.default_radius_meter} /></MapContainer></div>
      <div style={{ padding: 15 }}>
        <Field label="Location name" value={form.location_name} onChange={(v: string) => setForm({ ...form, location_name: v })} />
        <div className="grid2" style={{ marginTop: 13 }}>
          <Field label="Latitude" type="number" value={String(form.latitude)} onChange={(v: string) => { const latitude = Number(v); setForm({ ...form, latitude }); setMapCenter([latitude, form.longitude]); }} />
          <Field label="Longitude" type="number" value={String(form.longitude)} onChange={(v: string) => { const longitude = Number(v); setForm({ ...form, longitude }); setMapCenter([form.latitude, longitude]); }} />
        </div>
        <Field label="Radius (m)" type="number" value={String(form.default_radius_meter)} onChange={(v: string) => setForm({ ...form, default_radius_meter: Number(v) })} />
        <button className="btn ghost mt" type="button" disabled={isAnyBusy} onClick={useCurrentLocation}><Ic name="pin" /> {isBusy("use-current-location") ? "Capturing…" : "Use current location"}</button>
        <button className="btn mt" type="button" disabled={isAnyBusy || !form.location_name} onClick={save}><Ic name="check" /> {isBusy("save-location") ? "Saving…" : "Save location"}</button>
      </div>
    </div>}
    <div className="card mt">
      <Select label="Employee" value={employee} onChange={loadEmployeeLocations} options={employeeOptions} />
      <Select label="Location" value={location} onChange={setLocation} options={locationOptions} />
      <button className="btn ghost mt" type="button" disabled={isAnyBusy || !employee || !location} onClick={assign}><Ic name="plus" /> {isBusy("assign-location") ? "Assigning…" : "Assign location"}</button>
    </div>
    <div className="sec-lab">Saved locations</div>
    <div className="list card" style={{ padding: "4px 15px" }}>
      {(data.locations || []).length ? data.locations.map((item: any) => (
        <div className="row" key={item.name}><div className="prow" style={{ border: 0, padding: 0, flex: 1 }}><div className="pi"><Ic name="building" /></div><div className="pt"><strong>{item.location_name || item.name}</strong><span>{item.latitude}, {item.longitude} · {item.default_radius_meter} m</span></div></div>{caps?.can_manage_masters && <button className="btn danger sm" style={{ width: "auto", padding: "0 12px" }} type="button" disabled={isAnyBusy} onClick={() => deleteLocation(item.name, item.location_name)}>{isBusy(`delete-location-${item.name}`) ? "…" : "Delete"}</button>}</div>
      )) : <div className="empty"><h3>No locations</h3><p>No saved locations yet.</p></div>}
    </div>
    <div className="sec-lab">Employee assignments</div>
    <div className="list card" style={{ padding: "4px 15px" }}>
      {employee ? (employeeLocations.length ? employeeLocations.map((item: any) => (
        <div key={item.assignment || item.name}>
          <div className="row" style={{ gap: 6 }}><div className="prow" style={{ border: 0, padding: 0, flex: 1 }}><div className="pi"><Ic name="pin" /></div><div className="pt"><strong>{item.location_name || item.name}</strong><span>{item.radius_meter} m radius</span></div></div>{assignmentButtons(item.assignment, Number(item.radius_meter), item.location_name || item.name, (employeeOptions.find((o: any) => o.value === employee) || {}).label, employeeLocations.length === 1)}</div>
          {radiusEditor(item.assignment, 0)}
        </div>
      )) :<div className="empty"><h3>No assignments</h3><p>No active assignments for selected employee.</p></div>) : <div className="empty"><h3>Select employee</h3><p>Select an employee to view assignments.</p></div>}
    </div>
    {data.staffLocations && <>
      <div className="sec-lab">Staff locations <span className="num" style={{ color: "var(--faint)" }}>{staff.filter((s: any) => (s.locations || []).length).length}/{staff.length} assigned</span></div>
      <div className="inp" style={{ marginBottom: 6 }}><Ic name="search" /><input value={staffQuery} onChange={(e) => setStaffQuery(e.target.value)} placeholder="Search name, post, project or location" /></div>
      <label style={{ display: "flex", gap: 8, alignItems: "center", margin: "2px 2px 8px", fontSize: 13, color: "var(--faint)" }}><input type="checkbox" checked={staffNoLoc} onChange={(e) => setStaffNoLoc(e.target.checked)} /> Only staff without a location</label>
      <div className="list card" style={{ padding: "4px 15px" }}>
        {staffShown.length ? staffShown.slice(0, staffCap).map((s: any) => (
          <div key={s.employee} style={{ padding: "10px 0", borderBottom: "1px solid var(--hair)" }}>
            <div className="prow" style={{ border: 0, padding: 0, cursor: "pointer" }} onClick={() => loadEmployeeLocations(s.employee)}>
              <div className="pi"><Ic name="user" /></div>
              <div className="pt"><strong>{s.employee_name}</strong><span>{[s.employee, s.designation, s.project].filter(Boolean).join(" · ")}</span></div>
            </div>
            {(s.locations || []).length ? s.locations.map((l: any) => (
              <div key={l.assignment}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, padding: "6px 0 0 46px" }}>
                  <span style={{ flex: 1, fontSize: 13 }}>{l.location_name} <span style={{ color: "var(--faint)" }}>· {l.radius_meter} m</span></span>
                  {assignmentButtons(l.assignment, Number(l.radius_meter), l.location_name, s.employee_name, s.locations.length === 1)}
                </div>
                {radiusEditor(l.assignment, 46)}
              </div>
            )) :<div style={{ padding: "6px 0 0 46px", fontSize: 13, color: "var(--faint)" }}>No location assigned</div>}
          </div>
        )) : <div className="empty"><h3>No staff</h3><p>No staff match this search.</p></div>}
        {staffShown.length > staffCap && <div className="empty"><p>Showing {staffCap} of {staffShown.length}. Search to find others.</p></div>}
      </div>
    </>}
  </>;
}

function LeavePolicy({ types, flash, reload }: any) {
  const [form, setForm] = useState({ name: "", leave_type_name: "", is_lwp: false });
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const save = async () => {
    if (!form.name && !form.leave_type_name) { flash("Required fields", "Leave type is required."); return; }
    await runAction("save-leave-type", async () => { await call(API.saveLeaveType, form); await reload(); setForm({ name: "", leave_type_name: "", is_lwp: false }); }, { successTitle: "Leave type saved", errorTitle: "Save failed" });
  };
  return <>
    <div className="card">
      <div className="grid2">
        <Field label="Type code" value={form.name} onChange={(v: string) => setForm({ ...form, name: v.toUpperCase() })} />
        <Field label="Type name" value={form.leave_type_name} onChange={(v: string) => setForm({ ...form, leave_type_name: v })} />
      </div>
      <label style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 13, color: "var(--muted)", fontSize: 12.5, fontWeight: 600 }}><input type="checkbox" style={{ accentColor: "var(--iris)" }} checked={form.is_lwp} onChange={(e) => setForm({ ...form, is_lwp: e.target.checked })} /> LWP (unpaid)</label>
      <button className="btn mt" type="button" disabled={isAnyBusy} onClick={save}><Ic name="check" /> {isBusy("save-leave-type") ? "Saving…" : "Save leave type"}</button>
    </div>
    <div className="sec-lab">Configured leave types</div>
    <div className="list card" style={{ padding: "4px 15px" }}>
      {types.length ? types.map((t: any) => <div className="row" key={t.name}><div className="mid"><strong>{t.name}</strong><span>{t.leave_type_name || t.name}</span></div><Chip kind={t.is_lwp ? "pend" : "ok"}>{t.is_lwp ? "LWP" : "Paid"}</Chip></div>) : <div className="empty"><h3>None</h3><p>No leave types configured.</p></div>}
    </div>
  </>;
}

function ShiftPolicy({ policies, flash, reload }: any) {
  const [form, setForm] = useState<any>({ shift_name: "General", shift_start_time: "09:30:00", shift_end_time: "18:30:00", break_minutes: 60, full_day_minimum_hours: 8, half_day_minimum_hours: 4, late_coming_grace_minutes: 10, early_going_grace_minutes: 10, max_late_coming_allowed_per_month: 0, max_early_going_allowed_per_month: 0, max_short_hours_allowed_per_month: 0, action_after_late_limit: "Regularization Required", action_after_early_limit: "Regularization Required", action_after_short_hours_limit: "Regularization Required", is_active: 1 });
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const actionOptions = ["Warn Only", "Regularization Required", "Mark Half Day", "Mark LWP", "Block Attendance"];
  const save = async () => { await runAction("save-shift-policy", async () => { await call(API.saveShiftPolicy, form); await reload(); }, { successTitle: "Policy saved", errorTitle: "Policy failed" }); };
  return <>
    <div className="card">
      <div className="grid2">
        <Field label="Shift name" value={form.shift_name} onChange={(v: string) => setForm({ ...form, shift_name: v })} />
        <Field label="Start" type="time" value={String(form.shift_start_time || "").slice(0, 5)} onChange={(v: string) => setForm({ ...form, shift_start_time: v })} />
        <Field label="End" type="time" value={String(form.shift_end_time || "").slice(0, 5)} onChange={(v: string) => setForm({ ...form, shift_end_time: v })} />
        <Field label="Break (min)" type="number" value={String(form.break_minutes)} onChange={(v: string) => setForm({ ...form, break_minutes: Number(v) })} />
        <Field label="Full day hrs" type="number" value={String(form.full_day_minimum_hours)} onChange={(v: string) => setForm({ ...form, full_day_minimum_hours: Number(v) })} />
        <Field label="Half day hrs" type="number" value={String(form.half_day_minimum_hours)} onChange={(v: string) => setForm({ ...form, half_day_minimum_hours: Number(v) })} />
        <Field label="Late grace" type="number" value={String(form.late_coming_grace_minutes)} onChange={(v: string) => setForm({ ...form, late_coming_grace_minutes: Number(v) })} />
        <Field label="Early grace" type="number" value={String(form.early_going_grace_minutes)} onChange={(v: string) => setForm({ ...form, early_going_grace_minutes: Number(v) })} />
      </div>
      <Select label="Late action" value={form.action_after_late_limit} onChange={(v: string) => setForm({ ...form, action_after_late_limit: v })} options={actionOptions} />
      <Select label="Early action" value={form.action_after_early_limit} onChange={(v: string) => setForm({ ...form, action_after_early_limit: v })} options={actionOptions} />
      <Select label="Short hours action" value={form.action_after_short_hours_limit} onChange={(v: string) => setForm({ ...form, action_after_short_hours_limit: v })} options={actionOptions} />
      <label style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 13, color: "var(--muted)", fontSize: 12.5, fontWeight: 600 }}><input type="checkbox" style={{ accentColor: "var(--iris)" }} checked={Boolean(Number(form.is_active))} onChange={(e) => setForm({ ...form, is_active: e.target.checked ? 1 : 0 })} /> Active</label>
      <button className="btn mt" type="button" disabled={isAnyBusy} onClick={save}><Ic name="check" /> {isBusy("save-shift-policy") ? "Saving…" : "Save policy"}</button>
    </div>
    <div className="sec-lab">Policies</div>
    <div className="list card" style={{ padding: "4px 15px" }}>
      {policies.length ? policies.map((p: any) => <button className="row" style={{ width: "100%", textAlign: "left" }} key={p.name} type="button" onClick={() => setForm({ ...form, ...p })}><div className="mid"><strong>{p.shift_name}</strong><span>{String(p.shift_start_time).slice(0, 5)} → {String(p.shift_end_time).slice(0, 5)}</span></div><Chip kind={p.is_active ? "ok" : "pend"}>{p.is_active ? "Active" : "Inactive"}</Chip></button>) : <div className="empty"><h3>None</h3><p>No shift policy configured.</p></div>}
    </div>
  </>;
}

// ---- Full context shown to every approver (HOD / Department Head / HR) on leave, late-early and regularization requests.
function fmtApplied(v?: string) {
  if (!v) return "";
  const t = String(v).replace("T", " ");
  const [d, tm] = t.split(" ");
  return (fmtDMY(d) + " " + (tm ? tm.slice(0, 5) : "")).trim();
}
function hmOf(v?: string) { return v ? String(v).replace("T", " ").slice(11, 16) : "—"; }
function hmFromTime(t?: string) {
  if (!t) return "";
  const [h, m] = String(t).split(":");
  return `${String(h).padStart(2, "0")}:${(m || "00").padStart(2, "0")}`;
}
function monthLine(m: any) {
  return m ? `${m.month}: Late ${m.late} · Early ${m.early} · Half day ${m.half_day} · Absent ${m.absent}` : "";
}
function empLine(x: any) { return [x.ctx_designation, x.ctx_project, x.ctx_branch].filter(Boolean).join(" · "); }
function ApprovalDetails({ rows, reason, reasonLabel }: { rows: [string, any][]; reason?: string; reasonLabel?: string }) {
  const shown = rows.filter(([, v]) => v !== undefined && v !== null && v !== "");
  return <div style={{ marginTop: 10, padding: "9px 11px", borderRadius: 11, background: "var(--iris-tint)", fontSize: 11.5, lineHeight: 1.6 }}>
    <div style={{ marginBottom: 6 }}><span style={{ color: "var(--faint)" }}>{reasonLabel || "Reason"}: </span><b>{reason && String(reason).trim() ? reason : "—"}</b></div>
    {shown.map(([k, v]) => <div key={k} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}><span style={{ color: "var(--faint)", flexShrink: 0 }}>{k}</span><b style={{ textAlign: "right" }}>{v}</b></div>)}
  </div>;
}

// Missing Mark In/Out (self-service) issue types: HR just accepts or rejects the
// employee's claim - the actual Check-In/Check-Out punch is auto-filled server
// side from the employee's own shift start/end time, no manual time entry needed.
// Each maps to exactly one button label + the resulting regularization action.
const MISSING_PUNCH_APPROVE_ACTION: Record<string, { label: string; action: string }> = {
  "Missing Mark In": { label: "Approve Check-In", action: "Checked In" },
  "Missing Mark Out": { label: "Approve Check-Out", action: "Approved as Check-Out" },
  "Missing Mark In & Out": { label: "Approve Check-In & Out", action: "Approved as Present" },
  "Missing Mark In (Half Day)": { label: "Approve Check-In (Half Day)", action: "Marked Half Day" },
  "Missing Mark Out (Half Day)": { label: "Approve Check-Out (Half Day)", action: "Marked Half Day" },
  "Late Coming Check-in": { label: "Approve Late Coming", action: "Marked Late Coming" },
  "Early Going Check-out": { label: "Approve Early Going", action: "Marked Early Going" },
};

function Regularization({ items, flash, reload }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const decide = async (r: any, action: string) => {
    const name = r.name;
    // Approve is a single click, no remarks needed - only Reject asks for a reason.
    let remarks = "";
    if (action === "Rejected") {
      remarks = window.prompt("Reject reason") || "";
      if (!remarks.trim()) { flash("Reject Reason required", "Reject Reason required."); return; }
    }
    await runAction(`${action}-${name}`, async () => { await call(API.decideRegularization, { name, action, remarks }); await reload(); }, { successTitle: "Updated", successMessage: "Regularization updated.", errorTitle: "Update failed" });
  };
  return <>
    {items.length ? items.map((r: any) => {
      const missingPunch = MISSING_PUNCH_APPROVE_ACTION[r.issue_type];
      return <div className="card" style={{ marginBottom: 11 }} key={r.name}>
        <div style={{ display: "flex", alignItems: "center", gap: 11 }}><div className="qa" style={{ width: 38, height: 38, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center" }}><Ic name="refresh" style={{ width: 17, height: 17 }} /></div><div style={{ flex: 1, minWidth: 0 }}><strong style={{ fontSize: 13 }}>{r.employee_name || r.employee}</strong><div style={{ fontSize: 11, color: "var(--faint)" }}>{fmtDMY(r.attendance_date)} · {r.issue_type} · {r.policy_action || "Review"}</div></div></div>
        <ApprovalDetails reason={r.remarks} rows={[
          ["Employee", empLine(r)],
          ["Shift", r.ctx_shift],
          ["Date", fmtDMY(r.attendance_date)],
          ["Request", r.issue_type],
          ["Punches (IN / OUT)", (r.ctx_punch_in || r.ctx_punch_out) ? `${r.ctx_punch_in || "—"} / ${r.ctx_punch_out || "—"}` : "No punch"],
          ["Attendance (IN / OUT)", (r.in_time || r.out_time) ? `${hmOf(r.in_time)} / ${hmOf(r.out_time)}` : ""],
          ["Working hours (after break)", r.working_hours ? `${r.working_hours} h` : ""],
          ["Policy action", r.policy_action],
          ["Applied on", fmtApplied(r.creation)],
          ["This month", monthLine(r.ctx_month)],
        ]} />
        <div style={{ display: "flex", gap: 9, marginTop: 12, flexWrap: "wrap" }}>
          {missingPunch ? <>
            <button className="btn ok sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, missingPunch.action)}>{isBusy(`${missingPunch.action}-${r.name}`) ? "…" : missingPunch.label}</button>
            <button className="btn danger sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Rejected")}>Reject</button>
          </> : <>
            <button className="btn ok sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Approved as Present")}>{isBusy(`Approved as Present-${r.name}`) ? "…" : "Present"}</button>
            <button className="btn ghost sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Marked Half Day")}>Half day</button>
            <button className="btn ghost sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Marked Late Coming")}>Late coming</button>
            <button className="btn ghost sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Marked Early Going")}>Early going</button>
            <button className="btn danger sm" style={{ flex: 1, minWidth: 88 }} type="button" disabled={isAnyBusy} onClick={() => decide(r, "Rejected")}>Reject</button>
          </>}
        </div>
      </div>;
    }) : <div className="empty"><h3>All clear</h3><p>No pending regularization.</p></div>}
  </>;
}

function LeaveApproval({ leaves, flash, reload }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const decide = async (name: string, approve: boolean) => {
    const remarks = approve ? "" : window.prompt("Rejection remarks") || "";
    if (!approve && !remarks.trim()) { flash("Reject Reason required", "Reject Reason required."); return; }
    await runAction(`${approve ? "approve" : "reject"}-${name}`, async () => { await call(approve ? API.approveLeave : API.rejectLeave, { name, remarks }); reload(); }, { successTitle: approve ? "Approved" : "Rejected", successMessage: "Leave request updated.", errorTitle: approve ? "Approve failed" : "Reject failed" });
  };
  return <>
    {leaves.length ? leaves.map((l: any) => {
      const st = l.approval_status || l.jew_hrms_approval_status || l.status;
      const nm = l.employee_name || l.employee;
      return <div className="card" style={{ marginBottom: 11 }} key={l.name}>
        <div style={{ display: "flex", alignItems: "center", gap: 11 }}>
          <div className="qa" style={{ width: 38, height: 38, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 13 }}>{empInitials(nm)}</div>
          <div style={{ flex: 1, minWidth: 0 }}><strong style={{ fontSize: 13 }}>{nm}</strong><div style={{ fontSize: 11, color: "var(--faint)" }}>{l.leave_type} · <span className="num cy">{fmtDMY(l.from_date)} → {fmtDMY(l.to_date)}</span>{l.half_day ? " · Half day" : ""}</div></div>
          <Chip kind="pend">{st}</Chip>
        </div>
        <ApprovalDetails reason={l.description} rows={[
          ["Employee", empLine(l)],
          ["Shift", l.ctx_shift],
          ["Leave type", l.leave_type],
          ["From → To", `${fmtDMY(l.from_date)} → ${fmtDMY(l.to_date)}`],
          ["Days", l.total_leave_days !== undefined && l.total_leave_days !== null ? `${l.total_leave_days}${l.half_day ? " (half day)" : ""}` : ""],
          ["Balance of this leave type", l.ctx_leave_balance !== undefined && l.ctx_leave_balance !== null ? `${l.ctx_leave_balance} day(s)` : ""],
          ["Applied on", fmtApplied(l.creation)],
          ["Attendance this month", monthLine(l.ctx_month)],
          ["Dept Head chose", l.dh_day_decision],
        ]} />
        {(l.recent_leave_count !== undefined && l.recent_leave_count !== null) && <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 6 }}>Leave taken in last 15 days (approved + pending): <b>{l.recent_leave_count} day(s)</b></div>}
        {(l.recent_leave_after_count !== undefined && l.recent_leave_after_count !== null) && <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>Leave in next 15 days (approved + pending): <b>{l.recent_leave_after_count} day(s)</b></div>}
        <div style={{ display: "flex", gap: 9, marginTop: 12 }}>
          <button className="btn ok sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decide(l.name, true)}><Ic name="check" /> {isBusy(`approve-${l.name}`) ? "…" : st === "Pending Admin Approval" ? "Final approve" : "Approve"}</button>
          <button className="btn danger sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decide(l.name, false)}><Ic name="close" /> {isBusy(`reject-${l.name}`) ? "…" : "Reject"}</button>
        </div>
        <DayChoices kind="leave" item={l} reload={reload} runAction={runAction} isBusy={isBusy} isAnyBusy={isAnyBusy} />
      </div>;
    }) : <div className="empty"><h3>All clear</h3><p>No pending leave requests.</p></div>}
  </>;
}

function LateEarlyApproval({ items, flash, reload }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const decide = async (name: string, approve: boolean) => {
    const remarks = approve ? "" : window.prompt("Rejection remarks") || "";
    if (!approve && !remarks.trim()) { flash("Reject Reason required", "Reject Reason required."); return; }
    await runAction(`${approve ? "approve" : "reject"}-${name}`, async () => { await call(API.decideLateEarly, { name, decision: approve ? "Approved" : "Rejected", remarks }); reload(); }, { successTitle: approve ? "Approved" : "Rejected", successMessage: "Application updated.", errorTitle: approve ? "Approve failed" : "Reject failed" });
  };
  return <>
    {items.length ? items.map((a: any) => {
      const nm = a.employee_name || a.employee;
      return <div className="card" style={{ marginBottom: 11 }} key={a.name}>
        <div style={{ display: "flex", alignItems: "center", gap: 11 }}>
          <div className="qa" style={{ width: 38, height: 38, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 13 }}>{empInitials(nm)}</div>
          <div style={{ flex: 1, minWidth: 0 }}><strong style={{ fontSize: 13 }}>{nm}</strong><div style={{ fontSize: 11, color: "var(--faint)" }}>{a.application_type} · <span className="num cy">{fmtDMY(a.application_date)}</span> · {a.expected_time}</div></div>
          <Chip kind="pend">{a.status || "Pending"}</Chip>
        </div>
        <ApprovalDetails reason={a.reason} rows={[
          ["Employee", empLine(a)],
          ["Shift", a.ctx_shift || a.shift_name],
          ["Request", a.application_type],
          ["Date", fmtDMY(a.application_date)],
          [a.application_type === "Late Coming" ? "Coming at" : "Leaving at", hmFromTime(a.expected_time)],
          ["Punches today (IN / OUT)", (a.ctx_punch_in || a.ctx_punch_out) ? `${a.ctx_punch_in || "—"} / ${a.ctx_punch_out || "—"}` : "No punch yet"],
          ["Late + Early this month", a.ctx_month_late_early !== undefined ? `${a.ctx_month_late_early} (before this one)` : ""],
          ["Dept Head approved", a.dept_head_approved_by ? `${a.dept_head_approved_by} · ${fmtApplied(a.dept_head_approved_on)}` : ""],
          ["Applied on", fmtApplied(a.creation)],
          ["This month", monthLine(a.ctx_month)],
          ["Dept Head chose", a.dh_day_decision],
        ]} />
        <div style={{ display: "flex", gap: 9, marginTop: 12 }}>
          <button className="btn ok sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decide(a.name, true)}><Ic name="check" /> {isBusy(`approve-${a.name}`) ? "…" : "Approve"}</button>
          <button className="btn danger sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decide(a.name, false)}><Ic name="close" /> {isBusy(`reject-${a.name}`) ? "…" : "Reject"}</button>
        </div>
        <DayChoices kind="late_early" item={a} reload={reload} runAction={runAction} isBusy={isBusy} isAnyBusy={isAnyBusy} />
      </div>;
    }) : <div className="empty"><h3>All clear</h3><p>No pending Late Coming / Early Going requests.</p></div>}
  </>;
}

function CancellationApproval({ leaves, lateEarly, flash, reload }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const decideLeave = async (name: string, approve: boolean) => {
    const remarks = approve ? (window.prompt("Remarks (optional)") || "") : (window.prompt("Rejection remarks") || "");
    if (!approve && !remarks.trim()) { flash("Reject Reason required", "Reject Reason required."); return; }
    await runAction(`leavecancel-${approve ? "approve" : "reject"}-${name}`, async () => { await call(API.decideLeaveCancellation, { name, action: approve ? "approve" : "reject", remarks }); reload(); }, { successTitle: approve ? "Approved" : "Rejected", successMessage: "Cancellation updated.", errorTitle: approve ? "Approve failed" : "Reject failed" });
  };
  const decideLateEarly = async (name: string, approve: boolean) => {
    const remarks = approve ? (window.prompt("Remarks (optional)") || "") : (window.prompt("Rejection remarks") || "");
    if (!approve && !remarks.trim()) { flash("Reject Reason required", "Reject Reason required."); return; }
    await runAction(`lecancel-${approve ? "approve" : "reject"}-${name}`, async () => { await call(API.decideLateEarlyCancellation, { name, action: approve ? "approve" : "reject", remarks }); reload(); }, { successTitle: approve ? "Approved" : "Rejected", successMessage: "Cancellation updated.", errorTitle: approve ? "Approve failed" : "Reject failed" });
  };
  const empty = !leaves.length && !lateEarly.length;
  return <>
    {leaves.length > 0 && <div className="sec-lab">Leave cancellation requests</div>}
    {leaves.map((l: any) => {
      const nm = l.employee_name || l.employee;
      return <div className="card" style={{ marginBottom: 11 }} key={l.name}>
        <div style={{ display: "flex", alignItems: "center", gap: 11 }}>
          <div className="qa" style={{ width: 38, height: 38, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 13 }}>{empInitials(nm)}</div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <strong style={{ fontSize: 13 }}>{nm}</strong>
            <div style={{ fontSize: 11, color: "var(--faint)" }}>{l.leave_type} · original {fmtDMY(l.from_date)} → {fmtDMY(l.to_date)}</div>
            <div style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>Cancel: <span className="num cy">{fmtDMY(l.jew_cancel_from_date)} → {fmtDMY(l.jew_cancel_to_date)}</span> ({l.jew_cancel_days} day{Number(l.jew_cancel_days) === 1 ? "" : "s"})</div>
            {l.jew_cancel_reason && <div style={{ fontSize: 11, color: "var(--faint)", marginTop: 3 }}>{l.jew_cancel_reason}</div>}
          </div>
          <Chip kind="pend">Leave</Chip>
        </div>
        <div style={{ display: "flex", gap: 9, marginTop: 12 }}>
          <button className="btn ok sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decideLeave(l.name, true)}><Ic name="check" /> {isBusy(`leavecancel-approve-${l.name}`) ? "…" : "Approve"}</button>
          <button className="btn danger sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decideLeave(l.name, false)}><Ic name="close" /> {isBusy(`leavecancel-reject-${l.name}`) ? "…" : "Reject"}</button>
        </div>
      </div>;
    })}
    {lateEarly.length > 0 && <div className="sec-lab">Late / Early cancellation requests</div>}
    {lateEarly.map((a: any) => {
      const nm = a.employee_name || a.employee;
      return <div className="card" style={{ marginBottom: 11 }} key={a.name}>
        <div style={{ display: "flex", alignItems: "center", gap: 11 }}>
          <div className="qa" style={{ width: 38, height: 38, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 13 }}>{empInitials(nm)}</div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <strong style={{ fontSize: 13 }}>{nm}</strong>
            <div style={{ fontSize: 11, color: "var(--faint)" }}>{a.application_type} · <span className="num cy">{fmtDMY(a.application_date)}</span></div>
            {a.jew_cancel_reason && <div style={{ fontSize: 11, color: "var(--faint)", marginTop: 3 }}>{a.jew_cancel_reason}</div>}
          </div>
          <Chip kind="pend">Late/Early</Chip>
        </div>
        <div style={{ display: "flex", gap: 9, marginTop: 12 }}>
          <button className="btn ok sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decideLateEarly(a.name, true)}><Ic name="check" /> {isBusy(`lecancel-approve-${a.name}`) ? "…" : "Approve"}</button>
          <button className="btn danger sm" style={{ flex: 1 }} type="button" disabled={isAnyBusy} onClick={() => decideLateEarly(a.name, false)}><Ic name="close" /> {isBusy(`lecancel-reject-${a.name}`) ? "…" : "Reject"}</button>
        </div>
      </div>;
    })}
    {empty && <div className="empty"><h3>All clear</h3><p>No pending cancellation requests.</p></div>}
  </>;
}

function Employees({ employees, open, selectEmployee }: any) {
  const [query, setQuery] = useState("");
  const filtered = (employees || []).filter((employee: any) => `${employee.name} ${employee.employee_name || ""} ${employee.department || ""} ${employee.designation || ""} ${employee.project || ""}`.toLowerCase().includes(query.toLowerCase()));
  const openFace = (employee: any) => { selectEmployee(employee.name); open("face"); };
  return <>
    <div className="inp" style={{ marginBottom: 4 }}><Ic name="search" /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search by name or ID" /></div>
    <div className="sec-lab">All employees <span className="num" style={{ color: "var(--faint)" }}>{filtered.length}</span></div>
    <div className="list card" style={{ padding: "4px 15px" }}>
      {filtered.length ? filtered.map((e: any) => (
        <div className="row" key={e.name} onClick={() => openFace(e)} style={{ cursor: "pointer" }}>
          <div className="qa" style={{ width: 36, height: 36, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 12 }}>{empInitials(e.employee_name || e.name)}</div>
          <div className="mid"><strong>{e.employee_name || e.name}</strong><span>{[e.designation, e.project || e.department].filter(Boolean).join(" · ") || e.name}</span></div>
          <div style={{ display: "flex", gap: 6 }}><Chip kind={e.face_registered ? "ok" : "pend"}>Face</Chip><Chip kind={e.location_count ? "ok" : "pend"}>Loc</Chip></div>
        </div>
      )) : <div className="empty"><h3>No employees</h3><p>No employee data loaded.</p></div>}
    </div>
  </>;
}

function Approvers({ data }: any) {
  const [expanded, setExpanded] = useState<string | null>(null);
  const md = data.md || [];
  const hr = data.hr || [];
  const deptHeads = data.dept_heads || [];

  const personRow = (p: any, key: string) => (
    <div className="row" key={key}>
      <div className="qa" style={{ width: 36, height: 36, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 12 }}>{empInitials(p.name)}</div>
      <div className="mid"><strong>{p.name}</strong><span>{p.email}</span></div>
    </div>
  );

  return <>
    <div className="sec-lab">MD <span className="num" style={{ color: "var(--faint)" }}>{md.length}</span></div>
    <div className="list card" style={{ padding: "4px 15px", marginBottom: 14 }}>
      {md.length ? md.map((p: any) => personRow(p, `md-${p.user}`)) : <div className="empty"><h3>None configured</h3><p>No one holds the MD (JEW HRMS Owner) role.</p></div>}
    </div>

    <div className="sec-lab">HR <span className="num" style={{ color: "var(--faint)" }}>{hr.length}</span></div>
    <div className="list card" style={{ padding: "4px 15px", marginBottom: 14 }}>
      {hr.length ? hr.map((p: any) => personRow(p, `hr-${p.user}`)) : <div className="empty"><h3>None configured</h3><p>No one holds the HR (JEW HRMS HR) role.</p></div>}
    </div>

    <div className="sec-lab">Department Heads <span className="num" style={{ color: "var(--faint)" }}>{deptHeads.length}</span></div>
    {deptHeads.length ? deptHeads.map((d: any) => {
      const isOpen = expanded === d.email;
      return <div key={d.email} style={{ marginBottom: 11 }}>
        <div className="card" style={{ cursor: "pointer" }} onClick={() => setExpanded(isOpen ? null : d.email)}>
          <div style={{ display: "flex", alignItems: "center", gap: 11 }}>
            <div className="qa" style={{ width: 36, height: 36, borderRadius: 11, background: "var(--iris-tint)", color: "var(--iris)", display: "grid", placeItems: "center", fontFamily: "var(--font-mono)", fontWeight: 600, fontSize: 12 }}>{empInitials(d.name)}</div>
            <div style={{ flex: 1, minWidth: 0 }}><strong style={{ fontSize: 13 }}>{d.name}</strong><div style={{ fontSize: 11, color: "var(--faint)" }}>{d.email}</div></div>
            <Chip kind="pend">{d.team_count} {d.team_count === 1 ? "employee" : "employees"}</Chip>
          </div>
          {isOpen && <div className="rows" style={{ marginTop: 12, borderTop: "1px solid var(--line)", paddingTop: 8 }}>
            {d.team.map((t: any) => <div key={t.employee} style={{ fontSize: 12.5, padding: "5px 0" }}>{t.employee_name}</div>)}
          </div>}
        </div>
      </div>;
    }) : <div className="empty"><h3>None configured</h3><p>No employee has a Department Head assigned.</p></div>}
  </>;
}

// ref_state: the request's CURRENT status (Approved / Rejected / Cancelled / Pending ...) from get_notifications, so an
// approval request that has been decided shows it instead of still looking open. The message keeps its line breaks.
const NOTE_TONE: Record<string, [string, string]> = {
  ok: ["#15916A", "rgba(21,145,106,.12)"], err: ["#C8475E", "rgba(200,71,94,.11)"],
  pend: ["#B0741A", "rgba(176,116,26,.12)"], mut: ["#6B7280", "rgba(107,114,128,.12)"],
};
function noteWhen(c?: string) {
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(c || "");
  return m ? `${m[3]}/${m[2]}/${m[1]} ${m[4]}:${m[5]}` : "";
}
function Notifications({ items }: any) {
  return <>
    {items.length ? items.map((n: any, i: number) => {
      const tone = NOTE_TONE[n.ref_tone] || NOTE_TONE.mut;
      return <div className="qrow" key={i} style={{ alignItems: "flex-start", opacity: n.done ? 0.78 : 1 }}>
        <div className="qa"><Ic name="bell" style={{ width: 17, height: 17 }} /></div>
        <div className="qt">
          <strong style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>{n.title}
            {n.ref_state ? <em style={{ fontStyle: "normal", fontSize: 10.5, fontWeight: 600, padding: "2px 8px", borderRadius: 999, color: tone[0], background: tone[1] }}>{n.ref_state}</em> : null}
          </strong>
          <span style={{ whiteSpace: "pre-line", lineHeight: 1.5, marginTop: 3 }}>{n.message}</span>
          {n.details ? <span style={{ whiteSpace: "pre-line", lineHeight: 1.5, marginTop: 6, paddingTop: 6, borderTop: "1px dashed var(--hair)" }}>{n.details}</span> : null}
          {noteWhen(n.creation) ? <span style={{ marginTop: 4, opacity: 0.8 }}>{noteWhen(n.creation)}</span> : null}
        </div>
      </div>;
    }) : <div className="empty"><h3>No notifications</h3><p>You're all caught up.</p></div>}
  </>;
}

function Profile({ profile, open, onLogout, caps }: any) {
  const [loggingOut, setLoggingOut] = useState(false);
  const doLogout = async () => { setLoggingOut(true); try { await onLogout(); } finally { setLoggingOut(false); } };
  const name = profile?.employee_name || "Employee";
  return <>
    <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
      <div className="avatar">{empInitials(name)}</div>
      <div><strong style={{ fontSize: 17, letterSpacing: "-.02em" }}>{name}</strong>
        <div style={{ fontSize: 11.5, color: "var(--muted)" }}>{profile?.designation || profile?.department || "Employee"}</div>
        <span className="chip data" style={{ marginTop: 7 }}><Ic name="user" /> {profile?.employee || profile?.employee_id || ""}</span>
      </div>
    </div>
    <div className="card" style={{ marginTop: 16, padding: "4px 15px" }}>
      <div className="prow"><div className="pi"><Ic name="building" /></div><div className="pt"><strong>Department</strong><span>{profile?.department || "—"}</span></div></div>
      <div className="prow"><div className="pi"><Ic name="clock" /></div><div className="pt"><strong>Shift</strong></div><span className="pv">{profile?.default_shift || "General"}</span></div>
      <div className="prow"><div className="pi"><Ic name="user" /></div><div className="pt"><strong>Status</strong></div><span className="pv">{profile?.status || "Active"}</span></div>
      <div className="prow"><div className="pi"><Ic name="camera" /></div><div className="pt"><strong>Face</strong></div><span className="pv">{profile?.face_status?.pending ? "Waiting for approval" : profile?.face_status?.registered ? "Ready" : "Pending"}</span></div>
      <div className="prow"><div className="pi"><Ic name="mail" /></div><div className="pt"><strong>User</strong><span>{profile?.user_id || "—"}</span></div></div>
    </div>
    {(() => {
      const ap = profile?.approvers || caps?.my_approvers || {};
      const rows: [string, string][] = ap.sole
        ? [["All my requests", ap.dept_head]]
        : [["Department Head", ap.dept_head || "—"], ["Leave", ap.leave], ["Late / Early", ap.late_early], ["On Duty", ap.on_duty], ["Regularization", ap.regularization]];
      const shown = rows.filter(([, v]) => v);
      if (!shown.length) return null;
      return <>
        <div className="sec-lab">My approvers</div>
        <div className="card" style={{ padding: "4px 15px" }}>
          {shown.map(([k, v]) => <div className="prow" key={k}><div className="pi"><Ic name="check" /></div><div className="pt"><strong>{k}</strong><span>{v}</span></div></div>)}
        </div>
      </>;
    })()}
    <button className="btn ghost mt" type="button" onClick={() => open("settings")}><Ic name="gear" /> Settings</button>
    <button className="btn danger mt" type="button" disabled={loggingOut} onClick={doLogout}><Ic name="logout" /> {loggingOut ? "Logging out…" : "Log out"}</button>
  </>;
}

function SelfFace({ flash, me, onCameraActiveChange }: any) {
  const [image, setImage] = useState("");
  const [live, setLive] = useState<{ token: string; frames: string[] } | null>(null);
  const [fs, setFs] = useState<any>(null);
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const empId = me?.employee || me?.name || "";
  const loadStatus = async () => { try { setFs(await call(API.getFaceStatus, {})); } catch { /* status stays unknown */ } };
  useEffect(() => { void loadStatus(); }, []);
  const submit = async () => {
    if (!image) { flash("Capture first", "Take your face photo before sending it for approval."); return; }
    const res: any = await runAction("self-face", async () => call(API.registerMyFace, { face_image: image, ...(live ? { liveness_challenge: live.token, liveness_frames: live.frames } : {}) }), { successTitle: "Sent for approval", errorTitle: "Could not send" });
    if (res) { setImage(""); setLive(null); void loadStatus(); }
  };
  const pending = Boolean(fs?.pending);
  return <>
    <div className="card" style={{ marginBottom: 12 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <strong>My face</strong>
        <Chip kind={fs?.registered ? "ok" : "pend"} icon="camera">{fs?.registered ? "Active face registered" : "No active face yet"}</Chip>
        {pending && <Chip kind="pend" icon="clock">Waiting for approval</Chip>}
      </div>
      <p className="sub" style={{ marginTop: 10, fontSize: 12.5 }}>
        {pending ? "Your last photo is with your approver. You can send a new one - it replaces the pending request." : "Take a clear photo of your own face. Your approver checks it, and you can use it for attendance once approved."}
        {fs?.registered && !pending ? " Your current face keeps working until the new one is approved." : ""}
      </p>
      {fs?.rejected && <div className="warn" style={{ marginTop: 8, fontSize: 12.5 }}>Your last photo was rejected{fs.rejected_remarks ? `: ${fs.rejected_remarks}` : "."} Please register again.</div>}
    </div>
    <LiveCamera image={image} onCapture={(value: string) => { setImage(value); if (!value) setLive(null); }} flash={flash} onActiveChange={onCameraActiveChange} liveEmployee={empId} onLive={setLive} />
    <button className="btn mt" type="button" disabled={isAnyBusy || !image} onClick={submit}><Ic name="check" /> {isBusy("self-face") ? "Sending…" : "Send for approval"}</button>
  </>;
}

function FaceApproval({ requests, flash, reload }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const decide = async (r: any, decision: "Approved" | "Rejected") => {
    let remarks = "";
    if (decision === "Rejected") {
      remarks = window.prompt("Reason for rejection") || "";
      if (!remarks.trim()) { flash("Reason required", "Please enter a reason for the rejection."); return; }
    }
    await runAction(`face-${r.name}`, async () => { await call(API.decideFaceApproval, { name: r.name, decision, remarks }); await reload(); },
      { successTitle: decision === "Approved" ? "Face approved" : "Face rejected", successMessage: decision === "Approved" ? "The employee can now use this face for attendance." : "The employee was told to register again.", errorTitle: "Action failed" });
  };
  if (!requests.length) return <div className="empty"><h3>No face requests</h3><p>Nothing is waiting for your approval.</p></div>;
  return <>{requests.map((r: any) => <div className="card" key={r.name} style={{ marginBottom: 12 }}>
    {r.image ? <img src={r.image} alt="Face photo" style={{ width: "100%", maxHeight: 280, objectFit: "cover", borderRadius: 12 }} /> : <div className="sub">Photo not available.</div>}
    <div style={{ marginTop: 10 }}><strong>{r.employee_name}</strong>
      <div style={{ fontSize: 11.5, color: "var(--muted)" }}>{r.employee}{r.department ? ` · ${r.department}` : ""}</div>
      <div style={{ fontSize: 11.5, color: "var(--muted)" }}>{r.had_face ? "Replaces the current face (stays active until you approve)" : "First face for this employee"}</div></div>
    <div style={{ display: "flex", gap: 9, marginTop: 12 }}>
      <button className="btn ok" type="button" disabled={isAnyBusy} onClick={() => decide(r, "Approved")}><Ic name="check" /> {isBusy(`face-${r.name}`) ? "Saving…" : "Approve"}</button>
      <button className="btn ghost" type="button" disabled={isAnyBusy} onClick={() => decide(r, "Rejected")}><Ic name="close" /> Reject</button>
    </div>
  </div>)}</>;
}

// 10 Dec 2026 phone binding: a punch from any phone other than the registered one is refused and waits here for the Dept Head / HR
function PhoneApproval({ requests, flash, reload }: any) {
  const { runAction, isBusy, isAnyBusy } = useActionRunner(flash);
  const decide = async (r: any, decision: "Approved" | "Rejected") => {
    await runAction(`phone-${r.name}-${decision}`, async () => { await call(API.decidePhoneRequest, { employee: r.name, decision }); await reload(); },
      { successTitle: decision === "Approved" ? "Phone approved" : "Phone rejected", successMessage: decision === "Approved" ? "The employee can now mark attendance from the new phone." : "The employee keeps the registered phone.", errorTitle: "Action failed" });
  };
  if (!requests.length) return <div className="empty"><h3>No phone requests</h3><p>Nothing is waiting for your approval.</p></div>;
  return <>
    <p className="sub" style={{ marginBottom: 12 }}>Approve only if the employee really changed his phone. Someone else's phone or a cleared app also shows up here.</p>
    {requests.map((r: any) => <div className="card" key={r.name} style={{ marginBottom: 12 }}>
      <strong>{r.employee_name}</strong>
      <div style={{ fontSize: 11.5, color: "var(--muted)" }}>{r.name}{r.designation ? ` · ${r.designation}` : ""}</div>
      <ApprovalDetails reason="Use a new phone for attendance" reasonLabel="Request" rows={[
        ["Registered phone", r.jew_phone_info || "—"],
        ["Registered on", fmtApplied(r.jew_phone_bound_on)],
        ["New phone", r.jew_phone_request_info || "—"],
        ["Requested on", fmtApplied(r.jew_phone_request_on)],
      ]} />
      <div style={{ display: "flex", gap: 9, marginTop: 12 }}>
        <button className="btn ok" type="button" disabled={isAnyBusy} onClick={() => decide(r, "Approved")}><Ic name="check" /> {isBusy(`phone-${r.name}-Approved`) ? "Saving…" : "Approve"}</button>
        <button className="btn ghost" type="button" disabled={isAnyBusy} onClick={() => decide(r, "Rejected")}><Ic name="close" /> {isBusy(`phone-${r.name}-Rejected`) ? "Saving…" : "Reject"}</button>
      </div>
    </div>)}
  </>;
}

function Settings({ theme, setTheme, onLogout }: any) {
  const [loggingOut, setLoggingOut] = useState(false);
  const doLogout = async () => { setLoggingOut(true); try { await onLogout(); } finally { setLoggingOut(false); } };
  const dark = theme === "dark";
  return <>
    <div className="sec-lab">Language</div>
    <div className="card" style={{ padding: "12px 15px" }}>
      <div style={{ fontSize: 12.5, color: "var(--muted)", fontWeight: 600, marginBottom: 8 }}>Choose your app language</div>
      <LangPicker />
    </div>
    <div className="sec-lab">Appearance</div>
    <div className="card" style={{ padding: "4px 15px" }}>
      <div className="prow"><div className="pi"><Ic name={dark ? "moon" : "sun"} /></div><div className="pt"><strong>Dark theme</strong><span>Instrument mode for low light</span></div><button className={`switch ${dark ? "on" : ""}`} onClick={() => setTheme(dark ? "light" : "dark")} /></div>
    </div>
    <div className="sec-lab">Attendance</div>
    <div className="card" style={{ padding: "4px 15px" }}>
      <div className="prow"><div className="pi"><Ic name="camera" /></div><div className="pt"><strong>Face verification</strong><span>Required to mark attendance</span></div><Chip kind="ok">On</Chip></div>
      <div className="prow"><div className="pi"><Ic name="pin" /></div><div className="pt"><strong>Geofence check</strong><span>Must be on-site to punch</span></div><Chip kind="ok">On</Chip></div>
    </div>
    <div className="sec-lab">About</div>
    <div className="card" style={{ padding: "4px 15px" }}>
      <div className="prow"><div className="pt"><strong>Server</strong></div><span className="pv" style={{ color: "var(--muted)" }}>jewipl.duxdigitech.in</span></div>
      <div className="prow"><div className="pt"><strong>Mode</strong></div><span className="pv">Thin APK</span></div>
    </div>
    <button className="btn danger mt" type="button" disabled={loggingOut} onClick={doLogout}><Ic name="logout" /> {loggingOut ? "Logging out…" : "Log out"}</button>
    <div className="empty"><p>Built by <b style={{ color: "var(--muted)" }}>DUX Digitech</b> · Where business gets digital</p></div>
  </>;
}

const CAL_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const CAL_DOW = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
const calPad = (n: number) => String(n).padStart(2, "0");
const calISO = (y: number, m: number, d: number) => `${y}-${calPad(m + 1)}-${calPad(d)}`;
function calParse(v?: string) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(v || "");
  return m ? { y: Number(m[1]), m: Number(m[2]) - 1, d: Number(m[3]) } : null;
}

// In-app calendar (bottom sheet, same look as Select). A native <input type="date"> is
// device/WebView dependent: some phones show the field focused but never open the
// picker, and the OS locale decides the displayed format. This works the same on every
// device, always shows DD/MM/YYYY, and honours min / max (ISO yyyy-mm-dd strings).
function DateField({ label, value, onChange, icon, placeholder, min, max }: any) {
  const [open, setOpen] = useState(false);
  const now = new Date();
  const todayISO = calISO(now.getFullYear(), now.getMonth(), now.getDate());
  const sel = calParse(value);
  const [view, setView] = useState({ y: now.getFullYear(), m: now.getMonth() });
  const openSheet = () => {
    // Open on the selected month; else the nearest month inside the allowed range.
    const anchor = sel || (min && min > todayISO ? calParse(min) : null) || (max && max < todayISO ? calParse(max) : null);
    setView(anchor ? { y: anchor.y, m: anchor.m } : { y: now.getFullYear(), m: now.getMonth() });
    setOpen(true);
  };
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  const shift = (months: number) => setView((v) => { const t = v.y * 12 + v.m + months; return { y: Math.floor(t / 12), m: ((t % 12) + 12) % 12 }; });
  const blocked = (iso: string) => Boolean((min && iso < min) || (max && iso > max));
  const pick = (iso: string) => { onChange(iso); setOpen(false); };
  const lead = new Date(view.y, view.m, 1).getDay();
  const total = new Date(view.y, view.m + 1, 0).getDate();
  const cells: (number | null)[] = [...Array(lead).fill(null), ...Array.from({ length: total }, (_, i) => i + 1)];
  return <div className="field">
    <label>{label}</label>
    <button className="inp trigger" type="button" onClick={openSheet}>
      {icon && <Ic name={icon} />}
      <span className="tval" style={{ color: value ? "inherit" : "var(--faint)" }}>{value ? fmtDMY(value) : (placeholder || "DD/MM/YYYY")}</span>
    </button>
    {open && createPortal(
      <div className="select-layer" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setOpen(false); }}>
        <div className="date-sheet" role="dialog" aria-modal="true" aria-label={label}>
          <div className="select-sheet-head"><strong>{label}</strong><button className="ibtn" type="button" aria-label="Close" onClick={() => setOpen(false)}><Ic name="close" /></button></div>
          <div className="cal-nav">
            <button type="button" aria-label="Previous year" onClick={() => shift(-12)}>«</button>
            <button type="button" aria-label="Previous month" onClick={() => shift(-1)}>‹</button>
            <strong>{CAL_MONTHS[view.m]} {view.y}</strong>
            <button type="button" aria-label="Next month" onClick={() => shift(1)}>›</button>
            <button type="button" aria-label="Next year" onClick={() => shift(12)}>»</button>
          </div>
          <div className="cal-grid">
            {CAL_DOW.map((d) => <div className="cal-dow" key={d}>{d}</div>)}
            {cells.map((d, i) => {
              if (d === null) return <span key={`b${i}`} />;
              const iso = calISO(view.y, view.m, d);
              const cls = `cal-day${iso === value ? " sel" : ""}${iso === todayISO ? " today" : ""}`;
              return <button type="button" className={cls} key={iso} disabled={blocked(iso)} onClick={() => pick(iso)}>{d}</button>;
            })}
          </div>
          <div className="cal-foot">
            <button className="btn ghost" type="button" disabled={blocked(todayISO)} onClick={() => pick(todayISO)}>Today</button>
            {value ? <button className="btn ghost" type="button" onClick={() => pick("")}>Clear</button> : null}
          </div>
        </div>
      </div>, document.body)}
  </div>;
}

function Field({ label, value, onChange, type = "text", icon, placeholder, min, max }: any) {
  if (type === "date") return <DateField label={label} value={value} onChange={onChange} icon={icon} placeholder={placeholder} min={min} max={max} />;
  return <div className="field"><label>{label}</label><div className="inp">{icon && <Ic name={icon} />}<input type={type} value={value ?? ""} placeholder={placeholder} min={min} max={max} onChange={(e) => onChange(e.target.value)} /></div></div>;
}

function Select({ label, value, onChange, options, icon }: any) {
  const normalized = useMemo(() => (options || []).map((option: any) => {
    const optionValue = typeof option === "string" ? option : option.value;
    const baseText = typeof option === "string" ? option : option.label;
    const description = typeof option === "string" ? "" : option.description;
    const disabled = typeof option === "string" ? false : !!option.disabled;
    const text = description && description !== optionValue ? `${baseText} (${description})` : baseText;
    return { value: optionValue, label: baseText || optionValue, description, disabled, text };
  }), [options]);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const searchRef = useRef<HTMLInputElement | null>(null);
  const selected = normalized.find((o: any) => o.value === value);
  const filtered = normalized.filter((o: any) => `${o.label} ${o.description || ""} ${o.value}`.toLowerCase().includes(query.trim().toLowerCase()));
  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => searchRef.current?.focus(), 50);
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => { window.clearTimeout(timer); window.removeEventListener("keydown", onKey); };
  }, [open]);
  const choose = (nextValue: string) => { onChange(nextValue); setOpen(false); setQuery(""); };
  return <div className="field">
    <label>{label}</label>
    <button className="inp trigger" type="button" onClick={() => setOpen(true)}>{icon && <Ic name={icon} />}<span className="tval">{selected?.label || "Select"}</span><span className="chev"><Ic name="chevron" style={{ transform: "rotate(-90deg)" }} /></span></button>
    {open && createPortal(
      <div className="select-layer" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setOpen(false); }}>
        <div className="select-sheet" role="dialog" aria-modal="true" aria-label={label}>
          <div className="select-sheet-head"><strong>{label}</strong><button className="ibtn" type="button" aria-label="Close" onClick={() => setOpen(false)}><Ic name="close" /></button></div>
          <div className="inp"><Ic name="search" /><input ref={searchRef} value={query} onChange={(e) => setQuery(e.target.value)} placeholder={`Search ${label.toLowerCase()}`} /></div>
          <div className="select-options">
            <button className={`select-option ${!value ? "active" : ""}`} type="button" onClick={() => choose("")}><span>Select</span></button>
            {filtered.length ? filtered.map((o: any) => <button className={`select-option ${o.value === value ? "active" : ""}`} type="button" key={o.value} disabled={o.disabled} style={o.disabled ? { opacity: 0.45, cursor: "not-allowed" } : undefined} onClick={() => { if (!o.disabled) choose(o.value); }}><span>{o.label}</span>{o.description && <small>{o.description}</small>}</button>) : <div className="select-empty">No results found.</div>}
          </div>
        </div>
      </div>, document.body)}
  </div>;
}
