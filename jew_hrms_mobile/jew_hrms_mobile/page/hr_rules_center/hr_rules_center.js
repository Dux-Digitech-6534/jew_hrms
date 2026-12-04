// HR Rules Center – every section works like an app: list view, New button, Edit / Delete on every row, click a row → popup with details.
// Built-in rules: Edit = name, description and value; Delete = taken off the lists, saved value + overrides removed (app uses the
// original value), kept under "Deleted rules" where Restore brings it back.
// Values saved here are only read by attendance / leave / payroll code for rules marked "Used by the app" (site switch jew_hr_rules_live).
frappe.pages["hr-rules-center"].on_page_load = function (wrapper) {
	wrapper.hr_rules_center = new JEWRulesCenter(wrapper);
};

const HRRC = "jew_hrms_mobile.hr_rules_center.";
const hx = (s) => frappe.utils.escape_html(s === undefined || s === null ? "" : String(s));
const FIELD_TYPE = { int: "Int", float: "Float", check: "Check", select: "Autocomplete", text: "Data", time: "Time", date: "Date", json: "Small Text" };
const LEVEL_CODE = { Company: "C", Project: "P", Employee: "E" };
const LEVEL_TEXT = { "": "everyone only", C: "Company", CP: "Company / Project", CPE: "Company / Project / Employee", P: "Project" };
const LEVELS_OF = (codes) => ["Company", "Project", "Employee"].filter((l) => (codes || "").includes(LEVEL_CODE[l]));
const norm = (v) => (v === null || v === undefined ? "" : String(v));
const short = (s, n) => { s = norm(s); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
// DUX Design System icons: thin stroke, 24x24, 1.7 stroke, no emoji
const HRRC_ICONS = {
	filter: '<path d="M3 5h18l-7 8v6l-4-2v-4z"/>', clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
	building: '<path d="M5 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16"/><path d="M15 9h3a1 1 0 0 1 1 1v11"/><path d="M9 8h2M9 12h2M9 16h2"/><path d="M3 21h18"/>',
	rupee: '<path d="M7 5h10M7 9h10M16 5c0 4-3.5 5-6.5 5L16 19"/><path d="M7 9h3"/>', calendar: '<rect x="3.5" y="5" width="17" height="16" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
	search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>', sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/>',
	check: '<path d="M4 12.5 9 17.5 20 6.5"/>', user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
	users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.6A6.5 6.5 0 0 1 21.5 20"/>',
	alarm: '<circle cx="12" cy="13" r="7.5"/><path d="M12 9.5V13l2.5 1.5"/><path d="M4 5.5 7 3M20 5.5 17 3"/>',
	route: '<circle cx="6" cy="6" r="2.2"/><circle cx="18" cy="18" r="2.2"/><path d="M8.2 6H15a3 3 0 0 1 0 6H9a3 3 0 0 0 0 6h6.8"/>',
	bell: '<path d="M6 16v-5a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20.5a2 2 0 0 0 4 0"/>', shield: '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/>',
	wallet: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10h18"/><path d="M16 14.5h2"/>',
	list: '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1"/><circle cx="4.5" cy="12" r="1"/><circle cx="4.5" cy="18" r="1"/>',
	hard: '<path d="M4 17h16v2H4z"/><path d="M6 17a6 6 0 0 1 12 0"/><path d="M10 11V7.5h4V11"/>',
	layers: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>', close: '<path d="M6 6l12 12M18 6 6 18"/>',
	plus: '<path d="M12 5v14M5 12h14"/>',
};
const ico = (n) => `<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${HRRC_ICONS[n] || HRRC_ICONS.layers}</svg>`;
const SPECIAL_VIEWS = [["custom", "Custom rules", "layers"], ["policies", "Shift policies", "clock"], ["hierarchy", "Dept Heads", "users"], ["overrides", "Overrides", "filter"]];
const HRRC_RB = "jew_hrms_mobile.rule_builder.";
const HRRC_RE = "jew_hrms_mobile.rule_engine.";
const RB_DERIVED = ["project", "designation", "department", "employee", "has_dept_head"];
// JEW Shift Attendance Policy – exactly the fields of jew_shift_attendance_policy.json
const POLICY_ACTIONS = ["Warn Only", "Regularization Required", "Mark Half Day", "Mark LWP", "Block Attendance"];
const POLICY_DF = [
	{ fieldname: "shift_name", label: "Shift Name", fieldtype: "Data", reqd: 1 },
	{ fieldname: "shift_start_time", label: "Shift Start Time", fieldtype: "Time", reqd: 1, default: "09:30:00" },
	{ fieldname: "shift_end_time", label: "Shift End Time", fieldtype: "Time", reqd: 1, default: "18:30:00" },
	{ fieldname: "break_minutes", label: "Break Minutes", fieldtype: "Int", default: 60 },
	{ fieldname: "full_day_minimum_hours", label: "Full Day Minimum Hours", fieldtype: "Float", default: 8 },
	{ fieldname: "half_day_minimum_hours", label: "Half Day Minimum Hours", fieldtype: "Float", default: 4 },
	{ fieldname: "late_coming_grace_minutes", label: "Late Coming Grace Minutes", fieldtype: "Int", default: 10 },
	{ fieldname: "early_going_grace_minutes", label: "Early Going Grace Minutes", fieldtype: "Int", default: 10 },
	{ fieldname: "max_late_coming_allowed_per_month", label: "Max Late Coming Allowed Per Month", fieldtype: "Int", default: 0 },
	{ fieldname: "max_early_going_allowed_per_month", label: "Max Early Going Allowed Per Month", fieldtype: "Int", default: 0 },
	{ fieldname: "max_short_hours_allowed_per_month", label: "Max Short Hours Allowed Per Month", fieldtype: "Int", default: 0 },
	{ fieldname: "action_after_late_limit", label: "Action After Late Limit", fieldtype: "Autocomplete", options: POLICY_ACTIONS, default: "Regularization Required" },
	{ fieldname: "action_after_early_limit", label: "Action After Early Limit", fieldtype: "Autocomplete", options: POLICY_ACTIONS, default: "Regularization Required" },
	{ fieldname: "action_after_short_hours_limit", label: "Action After Short Hours Limit", fieldtype: "Autocomplete", options: POLICY_ACTIONS, default: "Regularization Required" },
	{ fieldname: "is_active", label: "Is Active", fieldtype: "Check", default: 1 },
];

class JEWRulesCenter {
	constructor(wrapper) {
		this.page = frappe.ui.make_app_page({ parent: wrapper, title: __("HR Rules Center"), single_column: true });
		this.scope = { company: "", project: "", employee: "" };
		this.view = "policies";
		this.q = "";
		this.tok = 0;
		this.page.set_secondary_action(__("Refresh"), () => this.load());
		this.page.add_menu_item(__("Change Log list"), () => frappe.set_route("List", "JEW Rules Change Log"));
		this.page.add_menu_item(__("Overrides list"), () => frappe.set_route("List", "JEW Rule Override"));
		this.page.add_menu_item(__("Global values (Settings)"), () => frappe.set_route("Form", "JEW HRMS Settings"));
		this.make();
		this.load();
	}

	// ------------------------------------------------------------ layout
	make() {
		this.$root = $(`<div class="hrrc">
			<div class="hrrc-hero"><div><div class="hrrc-eyebrow">${__("JEW HRMS · settings")}</div>
				<h1>HR Rules <span class="hrrc-grad">Center</span></h1>
				<p>${__("Every HR rule in one place. Pick a Company, Project or Employee to see and change the value that applies there; every change needs a reason and is logged.")}</p></div>
				<span class="hrrc-live"></span></div>
			<div class="hrrc-banner">${ico("shield")}<span class="hrrc-banner-text"></span></div>
			<div class="hrrc-card hrrc-accent">
				<div class="hrrc-eyebrow">${__("Apply rules to")}</div>
				<div class="hrrc-scopebar"><div class="sc-company"></div><div class="sc-project"></div><div class="sc-employee"></div>
					<div class="sc-actions"><button class="btn btn-default btn-sm sc-clear">${__("Clear")}</button></div></div>
				<div class="hrrc-crumb"></div>
			</div>
			<div class="hrrc-layout">
				<nav class="hrrc-nav"><div class="hrrc-search">${ico("search")}<input type="search" placeholder="${__("Search rules")}"></div><div class="hrrc-navlist"></div></nav>
				<div class="hrrc-body"></div>
			</div></div>`).appendTo(this.page.main);
		const mk = (sel, df) => frappe.ui.form.make_control({ parent: this.$root.find(sel), df, render_input: true });
		this.c_company = mk(".sc-company", { fieldtype: "Link", fieldname: "company", options: "Company", label: __("Company"),
			placeholder: __("All companies"), change: () => this.on_scope("company") });
		this.c_project = mk(".sc-project", { fieldtype: "Link", fieldname: "project", options: "Project", label: __("Project"),
			placeholder: __("All projects"), change: () => this.on_scope("project"),
			get_query: () => ({ query: HRRC + "project_query", filters: { company: this.c_company.get_value() || "" } }) });
		this.c_employee = mk(".sc-employee", { fieldtype: "Link", fieldname: "employee", options: "Employee", label: __("Employee"),
			placeholder: __("All employees"), change: () => this.on_scope("employee"),
			get_query: () => {
				const f = { status: "Active" };
				if (this.c_company.get_value()) f.company = this.c_company.get_value();
				if (this.c_project.get_value()) f.custom_project = this.c_project.get_value();
				return { filters: f };
			} });
		this.$root.find(".sc-clear").on("click", () => {
			this.silent = true;
			[this.c_company, this.c_project, this.c_employee].forEach((c) => c.set_value(""));
			this.silent = false;
			this.scope = { company: "", project: "", employee: "" };
			this.load();
		});
		this.$root.find(".hrrc-search input").on("input", frappe.utils.debounce((e) => { this.q = e.target.value.trim(); this.render(); }, 200));
	}

	on_scope(which) {
		if (this.silent) return;
		const v = { company: this.c_company.get_value() || "", project: this.c_project.get_value() || "", employee: this.c_employee.get_value() || "" };
		if (v[which] === this.scope[which]) return;
		this.silent = true;
		if (which === "company") { this.c_project.set_value(""); this.c_employee.set_value(""); v.project = ""; v.employee = ""; }
		if (which === "project") { this.c_employee.set_value(""); v.employee = ""; }
		setTimeout(() => (this.silent = false), 300);
		this.scope = v;
		this.load();
	}

	// ------------------------------------------------------------ data
	load() {
		const args = Object.assign({}, this.scope);
		return Promise.all([
			frappe.call({ method: HRRC + "get_center", args }),
			frappe.call({ method: HRRC + "scope_info", args }),
		]).then(([c, s]) => {
			this.data = c.message;
			this.info = s.message;
			this.$root.find(".hrrc-banner").toggleClass("live", !!this.data.live);
			this.$root.find(".hrrc-live").html(this.data.live
				? `<span class="hrrc-tag ok">${__("Rules Center live on this site")}</span>`
				: `<span class="hrrc-tag pend">${__("Recording only on this site")}</span>`);
			this.$root.find(".hrrc-banner-text").text(this.data.live
				? __("{0} rules marked “Used by the app” take effect as soon as you save them. All other rules are recorded and logged only; they are switched over in later phases.", [this.data.wired_count])
				: __("The HRMS app on this site still uses its built-in values (switch jew_hr_rules_live is off). Saving here records and logs the value; it does not change attendance, leave or payroll yet."));
			this.render_crumb();
			this.render();
		});
	}

	render_crumb() {
		const s = this.scope, e = this.info.employee;
		const parts = [s.company || (e && e.company) || __("All companies")];
		if (s.project || e) parts.push(e ? (e.project_name || __("No project")) : (this.info.projects.find((p) => p.name === s.project) || {}).project_name || s.project);
		if (e) parts.push(e.employee_name);
		let extra = "";
		if (e) {
			extra = `<span class="hrrc-tag">${__("Default shift")}: ${hx(e.default_shift || "—")}</span>
				<span class="hrrc-tag">${__("Dept Head chain")}: ${e.head_chain && e.head_chain.length ? e.head_chain.map(hx).join(" → ") : __("none set")}</span>`;
		}
		const lvl = this.data.scope_level;
		this.$root.find(".hrrc-crumb").html(`${parts.map((p) => `<b>${hx(p)}</b>`).join('<span class="sep">›</span>')}
			<span class="hrrc-tag ovr">${lvl ? __("Changes are saved for this {0} only", [__(lvl).toLowerCase()]) : __("Changes apply to everyone")}</span>${extra}`);
	}

	// ------------------------------------------------------------ small helpers
	rule_by_key(k) { return (this.data.rules || []).find((r) => r.key === k); }
	head_label(id) { return (this.data.heads.find((h) => h.id === id) || {}).label || id; }
	alive(tok) { return tok === this.tok; }

	fmt(r, v) {
		if (v === null || v === undefined || v === "") return "—";
		if (r && r.kind === "check") return cint(v) ? __("Yes") : __("No");
		if (typeof v === "object") return JSON.stringify(v);
		return String(v);
	}

	value_df(r, extra) {
		return Object.assign({ fieldtype: FIELD_TYPE[r.kind] || "Data", fieldname: "value", label: __("Value"),
			options: r.kind === "select" ? r.options : undefined }, extra || {});
	}

	kv(pairs) {
		return `<div class="hrrc-kv">${pairs.map(([k, v]) => `<div>${hx(k)}</div><div>${v}</div>`).join("")}</div>`;
	}

	// read-only table for popups: rows = array of arrays of cell HTML
	mini_table(cols, rows, empty) {
		return `<div class="hrrc-tablewrap"><table class="hrrc-table"><thead><tr>${cols.map((c) => `<th>${hx(c)}</th>`).join("")}</tr></thead><tbody>${
			rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${cols.length}" class="hrrc-small">${hx(empty || __("Nothing here yet."))}</td></tr>`}</tbody></table></div>`;
	}

	// list view: every row clickable (mouse + Enter) → onClick(item); optional filter box for long lists;
	// optional acts(item) → [{label, fn, disabled, danger, title}] shown as buttons in a last "Actions" column
	list_table($el, cols, items, cells, onClick, empty, search, acts) {
		const heads = acts ? cols.concat([__("Actions")]) : cols;
		const $w = $(`<div class="hrrc-tablewrap"><table class="hrrc-table hrrc-listview"><thead><tr>${heads.map((c, i) => `<th${acts && i === heads.length - 1 ? ' class="hrrc-actcell"' : ""}>${hx(c)}</th>`).join("")}</tr></thead><tbody></tbody></table></div>`).appendTo($el);
		const $tb = $w.find("tbody");
		if (!items.length) $tb.append(`<tr><td colspan="${heads.length}" class="hrrc-small">${hx(empty || __("Nothing here yet."))}</td></tr>`);
		items.forEach((it) => {
			const a = acts ? acts(it) || [] : [];
			const btns = acts ? `<td class="hrrc-actcell"><span class="hrrc-rowbtns">${a.map((x, i) => `<button class="btn btn-default btn-xs${x.danger ? " hrrc-del" : ""}" data-ra="${i}" ${x.disabled ? "disabled" : ""} title="${hx(x.title || "")}">${hx(x.label)}</button>`).join("")}</span></td>` : "";
			const $tr = $(`<tr class="hrrc-click" tabindex="0">${cells(it).map((c) => `<td>${c}</td>`).join("")}${btns}</tr>`).appendTo($tb);
			$tr.find("[data-ra]").on("click", (e) => { e.stopPropagation(); a[+$(e.currentTarget).attr("data-ra")].fn(it); });
			$tr.on("click", (e) => { if (!$(e.target).closest("a,button,input").length) onClick(it); });
			$tr.on("keydown", (e) => { if (e.key === "Enter") onClick(it); });
		});
		if (search && items.length > 6) {
			const $f = $(`<div class="hrrc-search hrrc-filter">${ico("search")}<input type="search" placeholder="${__("Filter this list")}"></div>`).insertBefore($w);
			$f.find("input").on("input", (e) => {
				const q = e.target.value.trim().toLowerCase();
				$tb.find("tr.hrrc-click").each((i, tr) => $(tr).toggle(!q || tr.textContent.toLowerCase().includes(q)));
			});
		}
		return $w;
	}

	toolbar($b, btns) {
		const $t = $('<div class="hrrc-toolbar"></div>').appendTo($b);
		btns.forEach((x) => $(`<button class="btn btn-${x.primary ? "primary" : "default"} btn-sm" ${x.disabled ? "disabled" : ""}>${x.icon ? ico(x.icon) : ""}<span>${hx(x.label)}</span></button>`)
			.on("click", x.fn).appendTo($t));
		if (!this.data.can_edit) $t.append(`<span class="hrrc-small">${__("View only – editing needs the JEW HRMS Rules Admin role.")}</span>`);
		return $t;
	}

	// detail popup: action buttons on top, then the HTML body. Each action fn gets the dialog.
	popup(title, html, actions, size) {
		const d = new frappe.ui.Dialog({ title, size: size || "large", fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		d.$wrapper.addClass("hrrc-pop");
		const bar = (actions || []).map((a, i) => `<button class="btn btn-${a.primary ? "primary" : "default"} btn-sm" data-a="${i}" ${a.disabled ? "disabled" : ""} title="${hx(a.title || "")}">${hx(a.label)}</button>`).join("");
		d.fields_dict.body.$wrapper.html(`<div class="hrrc-popbody">${bar ? `<div class="hrrc-actions">${bar}</div>` : ""}${html}</div>`);
		d.fields_dict.body.$wrapper.find(".hrrc-actions [data-a]").on("click", (e) => actions[+$(e.currentTarget).attr("data-a")].fn(d));
		d.show();
		return d;
	}

	form(title, fields, label, fn, size) {
		const d = new frappe.ui.Dialog({ title, size: size || "large", fields, primary_action_label: label, primary_action: (v) => fn(v, d) });
		d.$wrapper.addClass("hrrc-pop");
		d.show();
		return d;
	}

	ask_reason(title, label, fn, note) {
		const fields = [];
		if (note) fields.push({ fieldtype: "HTML", options: `<div class="hrrc-small hrrc-note">${note}</div>` });
		fields.push({ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 });
		return this.form(title, fields, label, (v, d) => fn(v.reason, d), "small");
	}

	run(method, args, d, msg, color) {
		return frappe.call({ method, args, freeze: true }).then((res) => {
			if (d) d.hide();
			if (msg) frappe.show_alert({ message: msg, indicator: color || "green" });
			return res.message;
		});
	}

	// ------------------------------------------------------------ nav + body
	render() {
		this.tok += 1;
		const d = this.data, n = {};
		d.rules.forEach((r) => (n[r.head] = (n[r.head] || 0) + 1));
		const items = SPECIAL_VIEWS.concat([["-"]])
			.concat(d.heads.map((h) => [h.id, h.label, h.icon, n[h.id]]))
			.concat([["-"], ["deleted", "Deleted rules", "close", (d.deleted || []).length], ["log", "Change log", "list"]]);
		const $nav = this.$root.find(".hrrc-navlist").empty();
		items.forEach(([id, label, icon, count]) => {
			if (id === "-") return $nav.append('<div class="sep"></div>');
			$(`<button class="${!this.q && this.view === id ? "on" : ""}">${ico(icon)}<span>${hx(__(label))}</span><span class="n">${count || ""}</span></button>`)
				.on("click", () => { this.q = ""; this.$root.find(".hrrc-search input").val(""); this.view = id; this.render(); })
				.appendTo($nav);
		});
		const $b = this.$root.find(".hrrc-body").empty();
		if (this.q) return this.render_search($b);
		const fn = { custom: "render_custom", policies: "render_policies", hierarchy: "render_hierarchy", overrides: "render_overrides", log: "render_log", deleted: "render_deleted" }[this.view];
		if (fn) return this[fn]($b);
		this.render_head($b, d.heads.find((h) => h.id === this.view) || d.heads[0]);
	}

	render_search($b) {
		const q = this.q.toLowerCase();
		const hits = this.data.rules.filter((r) => [r.label, r.help, r.key, r.code, r.sub, r.value].join(" ").toLowerCase().includes(q));
		$b.append(`<h3 class="hrrc-h">${ico("search")}${__("Search results")}</h3><p class="hrrc-lead">${__("{0} rules for “{1}”. Click a rule to open it.", [hits.length, hx(this.q)])}</p>`);
		this.render_rules($b, hits, true);
	}

	// ------------------------------------------------------------ rule heads (list view + popup)
	render_head($b, head) {
		const tok = this.tok;
		$b.append(`<h3 class="hrrc-h">${ico(head.icon)}${hx(head.label)}</h3><p class="hrrc-lead">${__("Use Edit or Delete on a rule, or click it to see its details, overrides and history. New rule adds your own rule to this section.")}</p>`);
		this.toolbar($b, [{ label: __("New rule"), icon: "plus", primary: 1, disabled: !this.data.can_edit, fn: () => this.edit_custom(null, head.id) }]);
		this.render_rules($b, this.data.rules.filter((r) => r.head === head.id));
		const $c = $(`<div class="hrrc-card"><div class="hrrc-eyebrow">${__("Custom rules in this section")}</div><div class="hrrc-cust hrrc-small">${__("Loading…")}</div></div>`).appendTo($b);
		Promise.all([this.ensure_meta(), frappe.call({ method: HRRC_RB + "list_rules", args: { head: head.id } })]).then(([m, res]) => {
			if (!this.alive(tok)) return;
			const $w = $c.find(".hrrc-cust").removeClass("hrrc-small").empty();
			this.custom_table($w, res.message || [], __("No custom rules in this section yet. Use New rule to add one."));
		});
		const gone = (this.data.deleted || []).filter((x) => x.head === head.id);
		if (gone.length) {
			const $g = $(`<div class="hrrc-card"><div class="hrrc-eyebrow">${__("Deleted rules in this section ({0})", [gone.length])}</div></div>`).appendTo($b);
			this.deleted_table($g, gone);
		}
	}

	// ------------------------------------------------------------ built-in rules: Edit / Delete / Restore
	rule_acts(r) {
		const can = this.data.can_edit, again = () => this.load();
		return [
			{ label: __("Edit"), disabled: !can, fn: () => this.edit_rule(r, again) },
			{ label: __("Delete"), danger: 1, disabled: !can, fn: () => this.delete_rule(r, again) },
		];
	}

	edit_rule(t, after) {
		const lvl = this.data.scope_level, allowed = !lvl || (t.levels || "").includes(LEVEL_CODE[lvl]);
		const cur = t.kind === "check" ? cint(t.value) : t.value;
		this.form(__("Edit rule: {0}", [t.label]), [
			{ fieldtype: "Data", fieldname: "label", label: __("Rule name"), reqd: 1, default: t.label,
				description: t.original_label && t.original_label !== t.label ? __("Original name: {0}", [t.original_label]) : "" },
			{ fieldtype: "Small Text", fieldname: "help", label: __("Description"), default: t.help || "" },
			{ fieldtype: "Section Break", label: __("Value") },
			{ fieldtype: "HTML", options: `<div class="hrrc-dialog-kv"><div>${__("Applies to")}</div><div><b>${lvl ? hx(__(lvl) + ": " + (this.data.scope_label || "")) : __("Everyone (global value)")}</b></div>
				<div>${__("Current value")}</div><div class="v">${hx(this.fmt(t, t.value))}</div>
				<div>${__("Original value")}</div><div class="v">${hx(this.fmt(t, t.original_value))}</div></div>
				${allowed ? "" : `<div class="hrrc-result warn hrrc-small">${__("This rule is set per {0}, not per {1}. Clear the scope to change the value for everyone, or use Add override. Name and description can still be changed.", [LEVEL_TEXT[t.levels || ""] || t.levels, __(lvl).toLowerCase()])}</div>`}` },
			this.value_df(t, { label: __("New value"), default: cur, read_only: allowed ? 0 : 1 }),
			{ fieldtype: "Date", fieldname: "effective_from", label: __("Effective from"), default: frappe.datetime.get_today(), reqd: 1,
				description: t.head === "payroll" ? __("Payroll rule: use the 1st of a month.") : "" },
			{ fieldtype: "Section Break" },
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 },
		], __("Save"), (v, d) => {
			const value = v.value === undefined || v.value === null ? "" : v.value;
			const change_value = allowed && norm(value) !== norm(cur) ? 1 : 0;
			const label = (v.label || "").trim(), help = (v.help || "").trim();
			if (!change_value && label === t.label && help === (t.help || "").trim()) return frappe.msgprint(__("Nothing has changed."));
			this.run(HRRC + "edit_rule", Object.assign({ key: t.key, reason: v.reason, label, help, value, change_value, effective_from: v.effective_from }, this.scope),
				d, __("Saved – see the Change log")).then(after);
		});
	}

	delete_rule(t, after) {
		const novr = t.overrides ? t.overrides.length : t.override_count || 0;
		const src = t.original_source === "legacy" ? __("the site_config / HR Settings value") : __("the code default");
		const note = __("<b>{0}</b> is taken off the lists. The value saved here is removed{1}, so the app goes back to the original value <b>{2}</b> ({3}).",
			[hx(t.label), novr ? __(" and its {0} override(s) are switched off", [novr]) : "", hx(short(this.fmt(t, t.original_value), 60)), src])
			+ (t.wired ? `<br><br>${__("This rule is used by the app, so attendance / leave / payroll follow the original value from now on.")}` : "")
			+ `<br><br>${__("You can bring it back from Deleted rules – its value and overrides come back too.")}`;
		this.ask_reason(__("Delete {0}?", [t.label]), __("Delete"), (reason, d) =>
			this.run(HRRC + "delete_builtin_rule", Object.assign({ key: t.key, reason }, this.scope), d, __("Rule deleted – it is under Deleted rules"), "orange").then(after), note);
	}

	render_deleted($b) {
		$b.append(`<h3 class="hrrc-h">${ico("close")}${__("Deleted rules")}</h3><p class="hrrc-lead">${__("Built-in rules taken off the lists. While a rule is deleted the app uses its original value. Restore brings the rule back with the value and overrides it had.")}</p>`);
		this.deleted_table($('<div class="hrrc-card"></div>').appendTo($b), this.data.deleted || [], true);
	}

	deleted_table($el, rows, search) {
		return this.list_table($el, [__("Rule"), __("Section"), __("App uses now"), __("Deleted"), __("Reason")], rows, (x) => [
			`<div class="hrrc-rl">${hx(x.label)}</div>${x.label !== x.original_label ? `<div class="hrrc-small">${hx(x.original_label)}</div>` : ""}`,
			`<span class="hrrc-small">${hx(this.head_label(x.head) + " → " + x.sub)}</span>`,
			`<span class="hrrc-data">${hx(short(this.fmt(x, x.global_value), 40))}</span>`,
			`<span class="hrrc-small">${hx(x.deleted_on ? frappe.datetime.str_to_user(x.deleted_on) : "")}<br>${hx(x.deleted_by_name || x.deleted_by || "")}</span>`,
			`<span class="hrrc-small">${hx(short(x.reason, 80))}</span>`,
		], (x) => this.restore_rule(x), __("No deleted rules."), search, (x) => [{ label: __("Restore"), disabled: !this.data.can_edit, fn: () => this.restore_rule(x) }]);
	}

	restore_rule(x) {
		if (!this.data.can_edit) return;
		const back = [];
		if (x.had_saved) back.push(__("value {0}", [hx(short(String(x.saved_value), 60))]));
		if ((x.override_names || []).length) back.push(__("{0} override(s)", [x.override_names.length]));
		this.ask_reason(__("Restore {0}?", [x.label]), __("Restore"), (reason, d) =>
			this.run(HRRC + "restore_builtin_rule", Object.assign({ key: x.key, reason }, this.scope), d, __("Rule restored")).then(() => this.load()),
			back.length ? __("<b>{0}</b> comes back to its section with its {1}.", [hx(x.label), back.join(" + ")])
				: __("<b>{0}</b> comes back to its section with its original value.", [hx(x.label)]));
	}

	render_rules($b, list, with_head) {
		const subs = [], keyOf = (r) => (with_head ? this.head_label(r.head) + " → " : "") + r.sub;
		list.forEach((r) => { if (!subs.includes(keyOf(r))) subs.push(keyOf(r)); });
		subs.forEach((k) => {
			const $c = $(`<div class="hrrc-card"><div class="hrrc-eyebrow">${hx(k)}</div></div>`).appendTo($b);
			this.list_table($c, [__("Rule"), __("Value"), __("Source"), __("Used by app"), __("Overrides")],
				list.filter((r) => keyOf(r) === k), (r) => this.rule_cells(r), (r) => this.open_rule(r.key), undefined, false, (r) => this.rule_acts(r));
		});
		if (!list.length) $b.append(`<div class="hrrc-card hrrc-small">${__("No rule matches.")}</div>`);
	}

	source_tag(r) {
		const lvl = this.data.scope_level;
		if (r.source === "override") {
			return `<span class="hrrc-tag ovr">${lvl && r.override_level === lvl ? __("Set for this {0}", [__(lvl).toLowerCase()]) : __("From {0}: {1}", [__(r.override_level), hx(r.override_label)])}</span>`;
		}
		return `<span class="hrrc-tag">${hx(r.source_label)}</span>`;
	}

	wired_tag(r) {
		if (!r.wired) return `<span class="hrrc-small">—</span>`;
		return this.data.live ? `<span class="hrrc-tag ok">${__("Used by the app")}</span>` : `<span class="hrrc-tag pend">${__("Connected – off on this site")}</span>`;
	}

	rule_cells(r) {
		const lvl = this.data.scope_level, locked = lvl && !(r.levels || "").includes(LEVEL_CODE[lvl]);
		return [
			`<div class="hrrc-rl">${hx(r.label)}</div><div class="hrrc-small">${hx(short(r.help, 120))}</div>${r.decision ? `<span class="hrrc-tag pend">${__("Decision open")}</span>` : ""}`,
			`<span class="hrrc-data">${hx(short(this.fmt(r, r.value), 48))}</span>${lvl && r.source === "override" ? `<div class="hrrc-small">${__("everyone")}: ${hx(short(this.fmt(r, r.global_value), 30))}</div>` : ""}`,
			this.source_tag(r) + (locked ? `<span class="hrrc-tag">${__("Set per {0}", [LEVEL_TEXT[r.levels || ""] || r.levels])}</span>` : ""),
			this.wired_tag(r),
			r.override_count ? `<span class="hrrc-data">${r.override_count}</span>` : `<span class="hrrc-small">—</span>`,
		];
	}

	open_rule(key) {
		frappe.call({ method: HRRC + "get_rule_detail", args: Object.assign({ key }, this.scope) }).then((res) => {
			const t = res.message, can = t.can_edit, lvl = t.scope_level;
			const reopen = () => { d.hide(); this.load().then(() => this.open_rule(key)); };
			const stat = (title, value, tag) => `<div class="hrrc-stat"><div class="hrrc-eyebrow">${hx(title)}</div><div class="hrrc-data big">${hx(short(this.fmt(t, value), 80))}</div><div>${tag}</div></div>`;
			const orows = (t.overrides || []).map((o, i) => [hx(__(o.level)), hx(o.target_label), `<span class="hrrc-data">${hx(short(this.fmt(t, o.value), 40))}</span>`,
				`<span class="hrrc-mono">${hx(o.from_date)}${o.to_date ? " → " + hx(o.to_date) : ""}</span>`, `<span class="hrrc-small">${hx(o.reason)}</span>`,
				`<span class="hrrc-rowbtns"><button class="btn btn-default btn-xs" data-oe="${i}" ${can ? "" : "disabled"}>${__("Edit")}</button><button class="btn btn-default btn-xs" data-od="${i}" ${can ? "" : "disabled"}>${__("Delete")}</button></span>`]);
			const lrows = (t.log || []).map((l) => [`<span class="hrrc-mono hrrc-small">${hx(frappe.datetime.str_to_user(l.creation))}</span>`, `<span class="hrrc-small">${hx(l.scope)}</span>`,
				`<span class="hrrc-mono">${hx(short(l.old_value, 40))}</span> → <span class="hrrc-data">${hx(short(l.new_value, 40))}</span>`, `<span class="hrrc-small">${hx(l.reason)}</span>`, `<span class="hrrc-small">${hx(l.owner)}</span>`]);
			const html = `<p class="hrrc-small">${hx(t.help)}</p>
				<div class="hrrc-popstats">
					${stat(lvl ? __("Here ({0}: {1})", [__(lvl), t.scope_label]) : __("Effective value"), t.value, this.source_tag(t))}
					${stat(__("Everyone (global)"), t.global_value, `<span class="hrrc-tag">${hx(t.global_source_label)}</span>`)}
					${stat(__("Original (code default)"), t.default, JSON.stringify(t.global_value) !== JSON.stringify(t.default) && String(t.global_value) !== String(t.default) ? `<span class="hrrc-tag pend">${__("Global value changed")}</span>` : `<span class="hrrc-tag ok">${__("Global value is original")}</span>`)}
				</div>
				${this.kv([
					[__("Key"), `<span class="hrrc-mono">${hx(t.key)}</span>`],
					...(t.renamed ? [[__("Original name"), hx(t.original_label)], [__("Original description"), `<span class="hrrc-small">${hx(t.original_help || "—")}</span>`]] : []),
					[__("Section"), hx(t.head_label + " → " + t.sub)],
					[__("Code location"), `<span class="hrrc-tag code">${hx(t.code || "—")}</span>`],
					[__("Kind"), hx(t.kind) + (t.options ? ` · <span class="hrrc-small">${hx(t.options.join(" / "))}</span>` : "")],
					[__("Can be set per"), hx(LEVEL_TEXT[t.levels || ""] || t.levels)],
					[__("Legacy source"), t.legacy ? `<span class="hrrc-mono">${hx(t.legacy)}</span>${t.legacy_value !== "" ? ` = <span class="hrrc-data">${hx(short(t.legacy_value, 60))}</span>` : ""}` : "—"],
					[__("Decision"), t.decision ? `<span class="hrrc-tag pend">${hx(t.decision)}</span>` : "—"],
					[__("Used by the app"), this.wired_tag(t)],
				])}
				${lvl && !t.level_allowed ? `<div class="hrrc-result warn hrrc-small">${__("This rule is set per {0}, not per {1}. Clear the scope to edit the global value, or use Add override.", [LEVEL_TEXT[t.levels || ""] || t.levels, __(lvl).toLowerCase()])}</div>` : ""}
				<div class="hrrc-eyebrow hrrc-sec">${__("Active overrides ({0})", [(t.overrides || []).length])}</div>
				${this.mini_table([__("Level"), __("Applies to"), __("Value"), __("From – To"), __("Reason"), ""], orows, __("No overrides – everyone gets the global value."))}
				<div class="hrrc-eyebrow hrrc-sec">${__("Last 10 changes")}</div>
				${this.mini_table([__("When"), __("Applies to"), __("Old → new"), __("Reason"), __("By")], lrows, __("No changes logged yet."))}`;
			const d = this.popup(t.label, html, [
				{ label: __("Edit rule"), primary: 1, disabled: !can, fn: () => this.edit_rule(t, reopen) },
				{ label: __("Add override"), disabled: !can || !t.levels, fn: () => this.override_dialog(t, null, reopen),
					title: t.levels ? "" : __("This rule can only be set for everyone") },
				{ label: __("Reset to original"), disabled: !can || !t.saved_in_settings, fn: () => this.reset_rule(t, reopen),
					title: t.saved_in_settings ? "" : __("The global value is already the original one") },
				{ label: __("Delete rule"), disabled: !can, fn: () => this.delete_rule(t, () => { d.hide(); this.load(); }) },
			]);
			d.$wrapper.find("[data-oe]").on("click", (e) => this.override_dialog(t, t.overrides[+$(e.currentTarget).attr("data-oe")], reopen));
			d.$wrapper.find("[data-od]").on("click", (e) => this.delete_override(t.overrides[+$(e.currentTarget).attr("data-od")], reopen));
		});
	}

	edit_value(t, after) {
		const lvl = t.scope_level;
		this.form(__("Change {0}", [t.label]), [
			{ fieldtype: "HTML", options: `<div class="hrrc-dialog-kv"><div>${__("Applies to")}</div><div><b>${lvl ? hx(__(lvl) + ": " + t.scope_label) : __("Everyone (global value)")}</b></div>
				<div>${__("Current value")}</div><div class="v">${hx(this.fmt(t, t.value))}</div></div>` },
			this.value_df(t, { label: __("New value"), default: t.kind === "check" ? cint(t.value) : t.value }),
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 },
			{ fieldtype: "Date", fieldname: "effective_from", label: __("Effective from"), default: frappe.datetime.get_today(), reqd: 1,
				description: t.head === "payroll" ? __("Payroll rule: use the 1st of a month.") : "" },
		], __("Confirm and save"), (v, d) => {
			const value = v.value === undefined ? "" : v.value;
			if (norm(value) === norm(t.value)) return frappe.msgprint(__("The value has not changed."));
			this.run(HRRC + "save_rule", Object.assign({ key: t.key, value, reason: v.reason, effective_from: v.effective_from }, this.scope), d,
				__("Saved – see the Change log")).then(after);
		});
	}

	reset_rule(t, after) {
		this.ask_reason(__("Reset {0} to original", [t.label]), __("Reset"), (reason, d) =>
			this.run(HRRC + "reset_rule", Object.assign({ key: t.key, reason }, this.scope), d, __("Reset – the original value applies to everyone")).then(after),
			__("The value saved in the Rules Center is removed. Everyone then gets the live site_config / HR Settings value, or the code default ({0}). Overrides stay as they are.", [hx(this.fmt(t, t.default))]));
	}

	// ------------------------------------------------------------ overrides (create / edit / delete)
	override_dialog(t, o, after) {
		const levels = LEVELS_OF(t.levels);
		if (!levels.length) return frappe.msgprint(__("{0} can only be set for everyone.", [t.label]));
		const s = this.scope, lvl = this.data.scope_level;
		let val = o ? o.value : t.value;
		if (t.kind === "check") val = cint(val);
		this.form(o ? __("Edit override: {0}", [t.label]) : __("Add override: {0}", [t.label]), [
			{ fieldtype: "HTML", options: `<div class="hrrc-small hrrc-note">${__("Can be set per")}: <b>${hx(levels.map((l) => __(l)).join(", "))}</b>. ${__("The most specific active override wins: Employee → Project → Company → everyone.")}</div>` },
			{ fieldtype: "Autocomplete", fieldname: "level", label: __("Level"), options: levels, reqd: 1,
				default: (o && o.level) || (lvl && levels.includes(lvl) ? lvl : levels[0]) },
			{ fieldtype: "Link", fieldname: "company", label: __("Company"), options: "Company", default: o ? o.company : s.company,
				depends_on: "eval:doc.level=='Company'" },
			{ fieldtype: "Link", fieldname: "project", label: __("Project"), options: "Project", default: o ? o.project : s.project,
				depends_on: "eval:doc.level=='Project'", get_query: () => ({ query: HRRC + "project_query", filters: { company: s.company || "" } }) },
			{ fieldtype: "Link", fieldname: "employee", label: __("Employee"), options: "Employee", default: o ? o.employee : s.employee,
				depends_on: "eval:doc.level=='Employee'", get_query: () => ({ filters: { status: "Active" } }) },
			{ fieldtype: "Column Break" },
			this.value_df(t, { default: val }),
			{ fieldtype: "Date", fieldname: "from_date", label: __("Effective from"), reqd: 1, default: (o && o.from_date) || frappe.datetime.get_today() },
			{ fieldtype: "Date", fieldname: "to_date", label: __("Effective to"), description: __("Blank = no end"), default: o && o.to_date },
			{ fieldtype: "Section Break" },
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 },
		], __("Save override"), (v, d) => {
			const data = { name: o ? o.name : "", rule_key: t.key, level: v.level, company: v.company || "", project: v.project || "",
				employee: v.employee || "", value: v.value === undefined ? "" : v.value, from_date: v.from_date, to_date: v.to_date || "" };
			this.run(HRRC + "save_override", { data: JSON.stringify(data), reason: v.reason }, d, __("Override saved – see the Change log")).then(after);
		});
	}

	delete_override(o, after) {
		this.ask_reason(__("Delete override"), __("Delete"), (reason, d) =>
			this.run(HRRC + "delete_override", { name: o.name, reason }, d, __("Override deleted – the inherited value applies"), "orange").then(after),
			__("{0} for {1}: {2} is deleted for good. The inherited value applies again.", [hx(o.rule_label), hx(__(o.level)), hx(o.target_label)]));
	}

	new_override() {
		const opts = this.data.rules.filter((r) => r.levels).map((r) => ({ value: r.key, label: `${r.label} (${this.head_label(r.head)})` }));
		this.form(__("New override"), [
			{ fieldtype: "Autocomplete", fieldname: "rule", label: __("Rule"), options: opts, reqd: 1,
				description: __("Only rules that can be set per Company, Project or Employee are listed.") },
		], __("Next"), (v, d) => {
			const r = this.rule_by_key(v.rule);
			if (!r) return frappe.msgprint(__("Pick a rule from the list."));
			d.hide();
			this.override_dialog(r, null, () => this.load());
		}, "small");
	}

	render_overrides($b) {
		const tok = this.tok;
		$b.append(`<h3 class="hrrc-h">${ico("filter")}${__("Overrides")}</h3><p class="hrrc-lead">${__("Rule values set for one Company, Project or Employee. The most specific one wins: Employee → Project → Company → everyone. With a scope selected, only overrides that apply to it are shown.")}</p>`);
		this.toolbar($b, [{ label: __("New override"), icon: "plus", primary: 1, disabled: !this.data.can_edit, fn: () => this.new_override() }]);
		frappe.call({ method: HRRC + "get_overrides", args: this.scope }).then((res) => {
			if (!this.alive(tok)) return;
			const $c = $('<div class="hrrc-card"></div>').appendTo($b);
			this.list_table($c, [__("Level"), __("Applies to"), __("Rule"), __("Value"), __("From – To"), __("Reason")], res.message || [], (o) => [
				hx(__(o.level)), hx(o.target_label), `${hx(o.rule_label)}<div class="hrrc-small">${hx(o.head)}</div>`,
				`<span class="hrrc-data">${hx(short(this.fmt(this.rule_by_key(o.rule_key), o.value), 40))}</span>`,
				`<span class="hrrc-mono">${hx(o.from_date)}${o.to_date ? " → " + hx(o.to_date) : ""}</span>`, `<span class="hrrc-small">${hx(short(o.reason, 80))}</span>`,
			], (o) => this.open_override(o), __("No overrides yet."), true, (o) => [
				{ label: __("Edit"), disabled: !this.data.can_edit, fn: () => this.override_dialog(this.rule_by_key(o.rule_key) || { key: o.rule_key, label: o.rule_label, kind: "text", levels: "CPE" }, o, () => this.load()) },
				{ label: __("Delete"), danger: 1, disabled: !this.data.can_edit, fn: () => this.delete_override(o, () => this.load()) },
			]);
		});
	}

	open_override(o) {
		const r = this.rule_by_key(o.rule_key) || { key: o.rule_key, label: o.rule_label, kind: "text", levels: "CPE" };
		const can = this.data.can_edit, done = () => { d.hide(); this.load(); };
		const d = this.popup(__("Override: {0}", [o.rule_label]), this.kv([
			[__("Rule"), `${hx(o.rule_label)} <span class="hrrc-mono hrrc-small">${hx(o.rule_key)}</span>`],
			[__("Section"), hx(o.head || "—")],
			[__("Level"), hx(__(o.level))],
			[__("Applies to"), `<b>${hx(o.target_label)}</b>`],
			[__("Value"), `<span class="hrrc-data">${hx(this.fmt(r, o.value))}</span>`],
			[__("Effective"), `<span class="hrrc-mono">${hx(o.from_date)} → ${hx(o.to_date || __("no end"))}</span>`],
			[__("Reason"), hx(o.reason || "—")],
			[__("Global value"), `<span class="hrrc-data">${hx(this.fmt(r, r.global_value))}</span>`],
		]), [
			{ label: __("Edit"), primary: 1, disabled: !can, fn: () => this.override_dialog(r, o, done) },
			{ label: __("Delete"), disabled: !can, fn: () => this.delete_override(o, done) },
			{ label: __("Open rule"), fn: () => { d.hide(); this.open_rule(o.rule_key); } },
		]);
	}

	// ------------------------------------------------------------ custom rules (list view + popup)
	ensure_meta() {
		if (this.rb) return Promise.resolve(this.rb);
		return frappe.call(HRRC_RB + "get_meta").then((res) => (this.rb = res.message));
	}

	custom_scope(r) {
		return [r.company, r.project_name || r.project, r.employee_name || r.employee].filter(Boolean).join(" › ") || __("Everyone");
	}

	mode_tag(mode) {
		return `<span class="hrrc-tag ${mode === "Active" ? "ok" : mode === "Shadow" ? "pend" : ""}">${hx(mode)}</span>`;
	}

	mode_text(mode) {
		return mode === "Active" ? __("actions run when the rule matches") : mode === "Shadow" ? __("evaluated and logged only – nothing changes") : __("ignored");
	}

	custom_table($el, rows, empty, search) {
		return this.list_table($el, [__("Name"), __("Trigger"), __("Scope"), __("Mode"), __("Section")], rows, (r) => [
			`<div class="hrrc-rl">${hx(r.rule_name)}</div><div class="hrrc-small">${hx(short(r.sentence, 120))}</div>`,
			`<span class="hrrc-tag code">${hx(r.trigger)}</span>`,
			`<span class="hrrc-small">${hx(this.custom_scope(r))}</span>`,
			this.mode_tag(r.mode),
			hx(r.head ? this.head_label(r.head) : "—"),
		], (r) => this.open_custom(r), empty, search, (r) => [
			{ label: __("Edit"), disabled: !this.data.can_edit, fn: () => this.edit_custom(r) },
			{ label: __("Delete"), danger: 1, disabled: !this.data.can_edit, fn: () => this.delete_custom(r, null) },
		]);
	}

	runs_table($el, rows, empty, search) {
		return this.list_table($el, [__("When"), __("Rule"), __("Employee"), __("Trigger"), __("Mode"), __("Outcome")], rows, (x) => [
			`<span class="hrrc-small">${hx(frappe.datetime.str_to_user(x.creation))}</span>`,
			`<div class="hrrc-rl">${hx(x.rule_name)}</div><div class="hrrc-small">${hx(short(x.actions_text || "", 90))}</div>`,
			`${hx(x.employee_name || "—")} <span class="hrrc-small">${hx(x.employee || "")}</span>`,
			`<span class="hrrc-tag code">${hx(x.trigger)}</span>`,
			this.mode_tag(x.mode),
			`<span class="hrrc-tag ${x.outcome === "Blocked" ? "err" : x.outcome === "Applied" ? "ok" : "pend"}">${hx(x.outcome)}</span>`,
		], (x) => this.open_run(x), empty, search);
	}

	open_run(x) {
		const checks = this.mini_table([__("Check"), __("Operator"), __("Rule value"), __("Seen"), __("Result")], (x.checks || []).map((c) => [
			hx(c.label), `<span class="hrrc-mono">${hx(c.operator)}</span>`, `<span class="hrrc-data">${hx(c.value)}</span>`,
			`<span class="hrrc-data">${hx(c.sample === null || c.sample === undefined || c.sample === "" ? "—" : c.sample)}</span>`,
			c.ok ? `<span class="hrrc-tag ok">${__("Yes")}</span>` : `<span class="hrrc-tag">${__("No")}</span>`]), __("No conditions – the rule matches every time."));
		const html = `${this.kv([
				[__("Rule"), hx(x.rule_name)],
				[__("When"), `<span class="hrrc-small">${hx(frappe.datetime.str_to_user(x.creation))}</span>`],
				[__("For date"), `<span class="hrrc-mono">${hx(x.for_date || "—")}</span>`],
				[__("Employee"), `${hx(x.employee_name || "—")} <span class="hrrc-small">${hx(x.employee || "")}</span>`],
				[__("Trigger"), hx(x.trigger)],
				[__("Mode"), this.mode_tag(x.mode)],
				[__("Outcome"), hx(x.outcome)],
				[__("Actions"), hx(x.actions_text || "—")],
				[__("What ran"), hx(x.message || (x.mode === "Shadow" ? __("nothing – Shadow mode") : "—"))],
				[__("Reference"), hx([x.reference_doctype, x.reference_name].filter(Boolean).join(" ") || "—")],
			])}
			<div class="hrrc-eyebrow hrrc-sec">${__("Conditions checked")}</div>${checks}`;
		this.popup(__("Rule run"), html, [
			{ label: __("Open rule"), fn: (d) => frappe.call(HRRC_RB + "list_rules").then((res) => {
				const r = (res.message || []).find((y) => y.name === x.rule);
				if (!r) { frappe.show_alert({ message: __("This rule was deleted"), indicator: "orange" }); return; }
				d.hide(); this.open_custom(r);
			}) },
		]);
	}

	render_custom($b) {
		const tok = this.tok;
		$b.append(`<h3 class="hrrc-h">${ico("layers")}${__("Custom rules")}</h3><p class="hrrc-lead">${__("Create your own rule: WHEN something happens, FOR a Company / Project / Employee, IF conditions match, THEN actions. Conditions and actions come from a fixed list – no code. Shadow = the rule is checked and every match is logged below, nothing changes. Active = its actions run. For now Active works with Block it with a message, Notify and Notify this email; actions that change attendance, approvals or leave stay Shadow-only.")}</p>`);
		this.toolbar($b, [{ label: __("New rule"), icon: "plus", primary: 1, disabled: !this.data.can_edit, fn: () => this.edit_custom() }]);
		Promise.all([this.ensure_meta(), frappe.call(HRRC_RB + "list_rules"), frappe.call(HRRC_RE + "list_runs", { limit: 200 })]).then(([m, l, runs]) => {
			if (!this.alive(tok)) return;
			if (!m.engine_on) $b.append(`<div class="hrrc-small">${__("The rule engine is switched off on this site (site_config jew_hr_rules_live) – no rule runs here.")}</div>`);
			const $c = $('<div class="hrrc-card"></div>').appendTo($b);
			this.custom_table($c, l.message || [], __("No custom rules yet."), true);
			$b.append(`<div class="hrrc-eyebrow hrrc-sec">${__("Recent runs")}</div><p class="hrrc-small">${__("Every time a Shadow or Active rule matched. Connected triggers: {0}. Click a line to see what was checked.", [m.connected.join(", ")])}</p>`);
			const $r = $('<div class="hrrc-card"></div>').appendTo($b);
			this.runs_table($r, runs.message || [], __("No rule has matched yet."), true);
		});
	}

	open_custom(r) {
		Promise.all([this.ensure_meta(), frappe.call(HRRC_RE + "list_runs", { rule: r.name, limit: 20 })]).then(([m, rr]) => {
			const runs = rr.message || [];
			const il = {}, al = {}, can = this.data.can_edit;
			m.inputs.forEach((i) => (il[i.key] = i.label));
			m.actions.forEach((a) => (al[a.key] = a.label));
			const conds = this.mini_table([__("Check"), __("Operator"), __("Value")], (r.conditions || []).map((c) =>
				[hx(il[c.input] || c.input), `<span class="hrrc-mono">${hx(c.operator)}</span>`, `<span class="hrrc-data">${hx(c.value)}</span>`]), __("No conditions – the rule matches every time."));
			const acts = this.mini_table([__("Action"), __("Value")], (r.actions || []).map((a) => [hx(al[a.action] || a.action), hx(a.parameter || "")]));
			const html = `<p class="hrrc-sentence">${hx(r.sentence)}</p>
				${this.kv([
					[__("Mode"), `${this.mode_tag(r.mode)} <span class="hrrc-small">${this.mode_text(r.mode)}</span>`],
					[__("Trigger"), `${hx(r.trigger)} ${m.connected.includes(r.trigger) ? `<span class="hrrc-tag ok">${__("connected")}</span>` : `<span class="hrrc-tag">${__("not connected yet")}</span>`}`],
					[__("Applies to"), hx(this.custom_scope(r))],
					[__("Section"), hx(r.head ? this.head_label(r.head) : "—")],
					[__("Conditions must"), hx(r.match === "Any" ? __("match any one") : __("all match"))],
					[__("Effective"), `<span class="hrrc-mono">${hx(r.from_date || "—")} → ${hx(r.to_date || __("no end"))}</span>`],
					[__("Description"), hx(r.description || "—")],
					[__("Last changed"), `<span class="hrrc-small">${hx(r.modified ? frappe.datetime.str_to_user(r.modified) : "")} ${hx(r.modified_by || "")}</span>`],
				])}
				<div class="hrrc-eyebrow hrrc-sec">${__("If")}</div>${conds}
				<div class="hrrc-eyebrow hrrc-sec">${__("Then")}</div>${acts}
				<div class="hrrc-eyebrow hrrc-sec">${__("Last 20 runs")}</div><div class="hrrc-runs"></div>`;
			const pop = this.popup(r.rule_name, html, [
				{ label: __("Edit"), primary: 1, disabled: !can, fn: (d) => { d.hide(); this.edit_custom(r); } },
				{ label: __("Test"), fn: () => this.test_custom(r) },
				{ label: __("Change mode"), disabled: !can, fn: (d) => this.custom_mode(r, d) },
				{ label: __("Delete"), disabled: !can, fn: (d) => this.delete_custom(r, d) },
			]);
			const $runs = pop && pop.$wrapper ? pop.$wrapper.find(".hrrc-runs") : $();
			if ($runs.length) this.runs_table($runs, runs, r.mode === "Off" ? __("The rule is Off – it does not run.") : __("No match yet."), false);
		});
	}

	custom_mode(r, pop) {
		const m = this.rb;
		const d = new frappe.ui.Dialog({
			title: __("Change mode – {0}", [r.rule_name]),
			fields: [
				{ fieldtype: "Autocomplete", fieldname: "mode", label: __("Mode"), reqd: 1, default: r.mode,
					options: m.modes.map((x) => ({ value: x, label: x, description: x === "Active" ? __("Actions run when the rule matches") : x === "Shadow" ? __("Checked and logged only – nothing changes") : __("Ignored") })) },
				{ fieldtype: "HTML", options: `<div class="hrrc-small">${__("Active works only for connected triggers ({0}) and only with Block it with a message, Notify and Notify this email. Try Shadow first and check the runs.", [m.connected.join(", ")])}</div>` },
				{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason for this change"), reqd: 1 },
			],
			primary_action_label: __("Change mode"),
			primary_action: (v) => this.run(HRRC_RB + "set_mode", { name: r.name, mode: v.mode, reason: v.reason }, d, __("Mode changed – see the Change log")).then((nr) => {
				pop.hide();
				this.render();
				this.open_custom(nr);
			}),
		});
		d.$wrapper.addClass("hrrc-pop");
		d.show();
	}

	delete_custom(r, pop) {
		this.ask_reason(__("Delete {0}?", [r.rule_name]), __("Delete"), (reason, d) =>
			this.run(HRRC_RB + "delete_rule", { name: r.name, reason }, d, __("Rule deleted – see the Change log"), "orange").then(() => {
				if (pop) pop.hide();
				this.render();
			}), __("The custom rule is deleted for good. Its last version is kept in the Change log."));
	}

	// ------------------------------------------------------------ rule builder (DS form: searchable dropdowns, condition / action rows)
	rb_ctl($slot, df, value) {
		const c = frappe.ui.form.make_control({ parent: $slot, df: Object.assign({ fieldname: "f" + Math.random().toString(36).slice(2, 8) }, df), render_input: true, only_input: true });
		c.refresh();
		if (value !== undefined && value !== null && value !== "") c.set_value(value);
		return c;
	}

	rb_read(c) {
		if (!c) return "";
		const v = c.get_input_value ? c.get_input_value() : c.get_value();
		return v === undefined || v === null ? "" : String(v).trim();
	}

	rb_value_df(i) {
		const link = { project: "Project", employee: "Employee", designation: "Designation", department: "Department" }[i && i.key];
		if (!i) return { fieldtype: "Data", placeholder: __("Value") };
		if (i.options) return { fieldtype: "Autocomplete", options: i.options, placeholder: __("Choose…") };
		if (link) return { fieldtype: "Link", options: link, placeholder: __("Search {0}…", [__(link)]),
			get_query: link === "Employee" ? () => ({ filters: { status: "Active" } }) : undefined };
		return { fieldtype: "Data", placeholder: i.type === "time" ? "HH:MM" : i.type === "number" ? __("Number") : __("Value") };
	}

	edit_custom(r, preset_head) {
		this.ensure_meta().then((m) => {
			const inputs = {}, actions = {};
			m.inputs.forEach((i) => (inputs[i.key] = i));
			m.actions.forEach((a) => (actions[a.key] = a));
			const trig = m.triggers.map((t) => ({ value: t, label: t, description: m.connected.includes(t) ? __("Connected") : __("Not connected yet – Shadow or Off only") }));
			const modes = m.modes.map((x) => ({ value: x, label: x, description: x === "Active" ? __("Actions run when the rule matches") : x === "Shadow" ? __("Checked and logged only – nothing changes") : __("Ignored") }));
			const heads = [{ value: "", label: __("Custom rules only") }].concat(this.data.heads.map((h) => ({ value: h.id, label: h.label })));
			const input_opts = m.inputs.map((i) => ({ value: i.key, label: i.label, description: i.options ? i.options.join(" / ") : __(i.type) }));
			const action_opts = m.actions.map((a) => ({ value: a.key, label: a.label, description: m.live_actions.includes(a.key) ? __("Can run live (Active)") : __("Shadow only for now") }));
			const d = new frappe.ui.Dialog({
				title: r ? __("Edit rule") : __("New rule"), size: "extra-large",
				fields: [
					{ fieldtype: "HTML", fieldname: "preview" },
					{ fieldtype: "Data", fieldname: "rule_name", label: __("Rule name"), reqd: 1, default: r && r.rule_name, placeholder: __("e.g. Late arrival after 10:30 needs HR") },
					{ fieldtype: "Autocomplete", fieldname: "trigger", label: __("When (trigger)"), options: trig, reqd: 1, default: (r && r.trigger) || m.triggers[2] },
					{ fieldtype: "Autocomplete", fieldname: "mode", label: __("Mode"), options: modes, reqd: 1, default: (r && r.mode) || "Shadow" },
					{ fieldtype: "Autocomplete", fieldname: "head", label: __("Show under section"), options: heads, default: (r && r.head) || preset_head || "",
						placeholder: __("Custom rules only") },
					{ fieldtype: "Column Break" },
					{ fieldtype: "Link", fieldname: "company", label: __("For company"), options: "Company", default: r && r.company, placeholder: __("Everyone") },
					{ fieldtype: "Link", fieldname: "project", label: __("For project"), options: "Project", default: r && r.project, placeholder: __("Every project"),
						get_query: () => ({ query: HRRC + "project_query", filters: { company: d.get_value("company") || "" } }) },
					{ fieldtype: "Link", fieldname: "employee", label: __("For employee"), options: "Employee", default: r && r.employee, placeholder: __("Every employee"),
						get_query: () => ({ filters: { status: "Active" } }) },
					{ fieldtype: "Date", fieldname: "from_date", label: __("Effective from"), default: (r && r.from_date) || frappe.datetime.get_today() },
					{ fieldtype: "Date", fieldname: "to_date", label: __("Effective to"), default: r && r.to_date, description: __("Blank = no end") },
					{ fieldtype: "Section Break", label: __("If") },
					{ fieldtype: "Autocomplete", fieldname: "match", label: __("Conditions must"), default: (r && r.match) || "All",
						options: [{ value: "All", label: __("All match") }, { value: "Any", label: __("Any one matches") }] },
					{ fieldtype: "HTML", fieldname: "conds" },
					{ fieldtype: "Section Break", label: __("Then") },
					{ fieldtype: "HTML", fieldname: "acts" },
					{ fieldtype: "Section Break" },
					{ fieldtype: "Small Text", fieldname: "description", label: __("Description"), default: r && r.description },
					{ fieldtype: "Column Break" },
					{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason for this change"), reqd: 1 },
				],
				primary_action_label: __("Save rule"),
				primary_action: () => {
					const data = collect();
					if (!data.actions.length) return frappe.msgprint(__("Add at least one action."));
					frappe.call({ method: HRRC_RB + "save_rule", freeze: true, args: { data: JSON.stringify(data), reason: data.reason } })
						.then((res) => { d.hide(); frappe.show_alert({ message: __("Rule saved – see the Change log"), indicator: "green" }); this.render(); this.open_custom(res.message); });
				},
				secondary_action_label: __("Test"),
				secondary_action: () => this.test_custom(collect()),
			});
			d.$wrapper.addClass("hrrc-pop");

			const conds = [], acts = [];
			const $conds = $(`<div class="hrrc-builder"></div>`).appendTo(d.fields_dict.conds.$wrapper);
			const $cadd = $(`<button type="button" class="hrrc-addrow">${ico("plus")}${__("Add condition")}</button>`).appendTo(d.fields_dict.conds.$wrapper);
			const $acts = $(`<div class="hrrc-builder"></div>`).appendTo(d.fields_dict.acts.$wrapper);
			const $aadd = $(`<button type="button" class="hrrc-addrow">${ico("plus")}${__("Add action")}</button>`).appendTo(d.fields_dict.acts.$wrapper);

			const cond_row = (c) => {
				c = c || {};
				const row = { $el: $(`<div class="hrrc-brow"><div class="s-in"></div><div class="s-op"></div><div class="s-val"></div><button type="button" class="x" title="${__("Remove")}">${ico("close")}</button></div>`).appendTo($conds) };
				const build_rest = (keep, key) => {
					const i = inputs[key !== undefined ? key : this.rb_read(row.input)];
					row.$el.find(".s-op, .s-val").empty();
					const ops = i ? m.ops[i.type] : [];
					row.op = this.rb_ctl(row.$el.find(".s-op"), { fieldtype: "Autocomplete", options: ops, placeholder: __("Operator") },
						keep && ops.includes(keep.operator) ? keep.operator : ops[0]);
					row.val = this.rb_ctl(row.$el.find(".s-val"), this.rb_value_df(i), keep ? keep.value : "");
				};
				row.input = this.rb_ctl(row.$el.find(".s-in"), { fieldtype: "Autocomplete", options: input_opts, placeholder: __("Choose what to check…") }, c.input);
				build_rest(c, c.input || "");   // the saved key – the control fills its input asynchronously
				row.input.$input.on("awesomplete-selectcomplete change", () => { const k = this.rb_read(row.input); if (k !== row.last) { row.last = k; build_rest(null); preview(); } });
				row.last = c.input || "";
				row.$el.find(".x").on("click", () => { row.$el.remove(); conds.splice(conds.indexOf(row), 1); preview(); });
				conds.push(row);
			};
			const act_row = (a) => {
				a = a || {};
				const row = { $el: $(`<div class="hrrc-brow act"><div class="s-in"></div><div class="s-val"></div><div class="s-tag"></div><button type="button" class="x" title="${__("Remove")}">${ico("close")}</button></div>`).appendTo($acts) };
				const build_rest = (keep, key) => {
					const k = key !== undefined ? key : this.rb_read(row.action), x = actions[k];
					row.$el.find(".s-val, .s-tag").empty();
					const df = !x ? { fieldtype: "Data", placeholder: __("Value") } : x.options ? { fieldtype: "Autocomplete", options: x.options, placeholder: __("Choose…") }
						: { fieldtype: "Data", placeholder: k === "block" ? __("Message the employee sees") : __("name@example.com") };
					row.val = this.rb_ctl(row.$el.find(".s-val"), df, keep ? keep.parameter : "");
					if (x) row.$el.find(".s-tag").html(m.live_actions.includes(k) ? `<span class="hrrc-tag ok">${__("runs live")}</span>` : `<span class="hrrc-tag pend">${__("Shadow only")}</span>`);
				};
				row.action = this.rb_ctl(row.$el.find(".s-in"), { fieldtype: "Autocomplete", options: action_opts, placeholder: __("Choose an action…") }, a.action);
				build_rest(a, a.action || "");
				row.action.$input.on("awesomplete-selectcomplete change", () => { const k = this.rb_read(row.action); if (k !== row.last) { row.last = k; build_rest(null); preview(); } });
				row.last = a.action || "";
				row.$el.find(".x").on("click", () => { row.$el.remove(); acts.splice(acts.indexOf(row), 1); preview(); });
				acts.push(row);
			};
			((r && r.conditions) || []).forEach(cond_row);
			((r && r.actions) || []).forEach(act_row);
			if (!conds.length) cond_row();
			if (!acts.length) act_row();
			$cadd.on("click", () => { cond_row(); });
			$aadd.on("click", () => { act_row(); });

			const collect = () => {
				const v = d.get_values(true) || {};
				return {
					name: (r && r.name) || "", rule_name: (v.rule_name || "").trim(), trigger: v.trigger || "", mode: v.mode || "Shadow", head: v.head || "",
					company: v.company || "", project: v.project || "", employee: v.employee || "", from_date: v.from_date || "", to_date: v.to_date || "",
					match: v.match || "All", description: v.description || "", reason: v.reason || "",
					conditions: conds.map((c) => ({ input: this.rb_read(c.input), operator: this.rb_read(c.op), value: this.rb_read(c.val) })).filter((c) => c.input),
					actions: acts.map((a) => ({ action: this.rb_read(a.action), parameter: this.rb_read(a.val) })).filter((a) => a.action),
				};
			};
			const preview = frappe.utils.debounce(() => {
				const x = collect();
				const scope = [x.company, x.project, x.employee].filter(Boolean).join(" › ") || __("everyone");
				const cs = x.conditions.map((c) => `${(inputs[c.input] || {}).label || c.input} ${c.operator} ${c.value || "…"}`);
				const as = x.actions.map((a) => `${(actions[a.action] || {}).label || a.action}${a.parameter ? ": " + a.parameter : ""}`);
				d.fields_dict.preview.$wrapper.html(`<div class="hrrc-sentence">${ico("layers")} ${hx(__("When {0} for {1}", [x.trigger || "…", scope]))}${cs.length ? ", " + hx(__("if")) + " " + hx(cs.join(x.match === "Any" ? " " + __("or") + " " : " " + __("and") + " ")) : ""}, ${hx(__("then"))} ${hx(as.join(" " + __("and") + " ") || "…")}. <span class="hrrc-tag ${x.mode === "Active" ? "ok" : x.mode === "Shadow" ? "pend" : ""}">${hx(x.mode)}</span></div>`);
			}, 120);
			d.$wrapper.on("change input awesomplete-selectcomplete", preview);
			d.show();
			preview();
		});
	}

	test_custom(r) {
		const seen = [];
		(r.conditions || []).forEach((c) => { if (c.input && !RB_DERIVED.includes(c.input) && !seen.includes(c.input)) seen.push(c.input); });
		this.ensure_meta().then((m) => {
			const inputs = {};
			m.inputs.forEach((i) => (inputs[i.key] = i));
			const fields = [{ fieldtype: "HTML", options: `<div class="hrrc-small hrrc-note">${__("Nothing is saved. Project, designation, department and Dept Head come from the employee; fill in the other values as they would be at that moment.")}</div>` },
				{ fieldtype: "Link", fieldname: "employee", label: __("Sample employee"), options: "Employee", get_query: () => ({ filters: { status: "Active" } }) }];
			seen.forEach((k) => {
				const i = inputs[k] || { label: k, type: "text" };
				fields.push(i.options ? { fieldtype: "Autocomplete", fieldname: "v_" + k, label: i.label, options: i.options }
					: { fieldtype: "Data", fieldname: "v_" + k, label: i.label, placeholder: i.type === "time" ? "HH:MM" : i.type === "number" ? __("Number") : "" });
			});
			this.form(__("Test {0}", [r.rule_name || __("rule")]), fields, __("Run test"), (v) => {
				const sample = {};
				seen.forEach((k) => (sample[k] = v["v_" + k] || ""));
				frappe.call({ method: HRRC_RB + "test_rule", args: { data: JSON.stringify(r), employee: v.employee || "", sample: JSON.stringify(sample) } }).then((res) => {
					const t = res.message;
					const rows = t.checks.map((c) => [hx(c.label), `<span class="hrrc-mono">${hx(c.operator)}</span>`, `<span class="hrrc-data">${hx(c.value)}</span>`,
						`<span class="hrrc-data">${hx(c.sample === null || c.sample === undefined || c.sample === "" ? "—" : c.sample)}</span>`,
						c.ok ? `<span class="hrrc-tag ok">${__("Yes")}</span>` : `<span class="hrrc-tag">${__("No")}</span>`]);
					this.popup(t.match ? __("Rule matches – its actions would run") : __("Rule does not match"),
						`<div class="hrrc-result ${t.match ? "" : "warn"}" style="${t.match ? "background:var(--ok-bg);color:var(--ok)" : ""}">${t.scope_ok ? __("The employee is inside the rule's scope.") : __("The employee is outside the rule's scope.")}</div>
						<div class="hrrc-eyebrow hrrc-sec">${__("Conditions checked")}</div>${this.mini_table([__("Check"), __("Operator"), __("Rule value"), __("Sample"), __("Result")], rows, __("No conditions – the rule matches every time."))}`);
				});
			});
		});
	}

	// ------------------------------------------------------------ shift policies (list view + popup)
	render_policies($b) {
		const tok = this.tok;
		$b.append(`<h3 class="hrrc-h">${ico("clock")}${__("Shift policies")}</h3><p class="hrrc-lead">${__("JEW Shift Attendance Policy records on this site. Click a policy to see all its values, edit or delete it. Every change needs a reason and is logged.")}</p>`);
		this.toolbar($b, [{ label: __("New policy"), icon: "plus", primary: 1, disabled: !this.data.can_edit, fn: () => this.edit_policy(null) }]);
		frappe.call(HRRC + "get_policies").then((res) => {
			if (!this.alive(tok)) return;
			const $c = $('<div class="hrrc-card"></div>').appendTo($b);
			this.list_table($c, [__("Policy"), __("Timing"), __("Break"), __("Full / half"), __("Grace late / early"), __("Employees (default shift)"), __("Active")], res.message || [], (p) => [
				`<div class="hrrc-rl">${hx(p.shift_name)}</div>${p.warning ? `<span class="hrrc-tag err">${hx(p.warning)}</span>` : ""}`,
				`<span class="hrrc-mono">${hx(String(p.shift_start_time || "").slice(0, 5))}–${hx(String(p.shift_end_time || "").slice(0, 5))}</span>`,
				`<span class="hrrc-mono">${hx(p.break_minutes)} min</span>`,
				`<span class="hrrc-mono">${hx(p.full_day_minimum_hours)} h / ${hx(p.half_day_minimum_hours)} h</span>`,
				`<span class="hrrc-mono">${hx(p.late_coming_grace_minutes)} / ${hx(p.early_going_grace_minutes)} min</span>`,
				`<span class="hrrc-data">${hx(p.employees)}</span>`,
				p.is_active ? `<span class="hrrc-tag ok">${__("Yes")}</span>` : `<span class="hrrc-tag">${__("No")}</span>`,
			], (p) => this.open_policy(p.name), __("No shift policies yet."), true, (p) => [
				{ label: __("Edit"), disabled: !this.data.can_edit, fn: () => frappe.call({ method: HRRC + "get_policy", args: { name: p.name } }).then((res) => this.edit_policy(res.message)) },
				{ label: __("Delete"), danger: 1, disabled: !this.data.can_edit, fn: () => this.delete_policy(p, null) },
			]);
		});
	}

	policy_val(df, v) {
		if (df.fieldtype === "Check") return cint(v) ? __("Yes") : __("No");
		if (df.fieldtype === "Time") return String(v || "").slice(0, 5) || "—";
		return v === null || v === undefined || v === "" ? "—" : String(v);
	}

	open_policy(name) {
		frappe.call({ method: HRRC + "get_policy", args: { name } }).then((res) => {
			const p = res.message, can = this.data.can_edit;
			const html = `${p.warning ? `<div class="hrrc-result warn"><b>${__("Check this policy")}</b><div class="hrrc-small">${hx(p.warning)}</div></div>` : ""}
				<div class="hrrc-popstats">
					<div class="hrrc-stat"><div class="hrrc-eyebrow">${__("Timing")}</div><div class="hrrc-data big">${hx(this.policy_val({ fieldtype: "Time" }, p.shift_start_time))}–${hx(this.policy_val({ fieldtype: "Time" }, p.shift_end_time))}</div></div>
					<div class="hrrc-stat"><div class="hrrc-eyebrow">${__("Employees (default shift)")}</div><div class="hrrc-data big">${hx(p.employees)}</div></div>
					<div class="hrrc-stat"><div class="hrrc-eyebrow">${__("Active")}</div><div>${p.is_active ? `<span class="hrrc-tag ok">${__("Yes")}</span>` : `<span class="hrrc-tag">${__("No")}</span>`}</div></div>
				</div>
				${this.kv(POLICY_DF.filter((df) => df.fieldname in p).map((df) => [__(df.label), `<span class="${["Int", "Float", "Time"].includes(df.fieldtype) ? "hrrc-mono" : ""}">${hx(this.policy_val(df, p[df.fieldname]))}</span>`])
					.concat([[__("Last changed"), `<span class="hrrc-small">${hx(frappe.datetime.str_to_user(p.modified))} ${hx(p.modified_by)}</span>`]]))}
				${p.employees ? `<div class="hrrc-small hrrc-note">${__("{0} active employees use this shift as default shift, so it cannot be deleted or renamed. Set it inactive instead, or change their default shift first.", [p.employees])}</div>` : ""}`;
			this.popup(p.shift_name, html, [
				{ label: __("Edit"), primary: 1, disabled: !can, fn: (d) => { d.hide(); this.edit_policy(p); } },
				{ label: __("Delete"), disabled: !can, fn: (d) => this.delete_policy(p, d) },
				{ label: __("Open form"), fn: (d) => { d.hide(); frappe.set_route("Form", "JEW Shift Attendance Policy", p.name); } },
			]);
		});
	}

	edit_policy(p) {
		const f = (n) => {
			const df = POLICY_DF.find((x) => x.fieldname === n);
			if (!df) return null;
			const out = Object.assign({}, df, { label: __(df.label) });
			if (p && n in p) out.default = p[n];
			return out;
		};
		const fields = [f("shift_name"), f("shift_start_time"), f("shift_end_time"), f("break_minutes"), { fieldtype: "Column Break" },
			f("full_day_minimum_hours"), f("half_day_minimum_hours"), f("late_coming_grace_minutes"), f("early_going_grace_minutes"),
			{ fieldtype: "Section Break", label: __("Monthly limits") }, f("max_late_coming_allowed_per_month"), f("max_early_going_allowed_per_month"),
			f("max_short_hours_allowed_per_month"), { fieldtype: "Column Break" }, f("action_after_late_limit"), f("action_after_early_limit"),
			f("action_after_short_hours_limit"), { fieldtype: "Section Break" }, f("is_active"),
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 }].filter(Boolean);
		this.form(p ? __("Edit policy {0}", [p.shift_name]) : __("New shift policy"), fields, __("Save policy"), (v, d) => {
			const data = { name: p ? p.name : "" };
			POLICY_DF.forEach((df) => { if (v[df.fieldname] !== undefined) data[df.fieldname] = v[df.fieldname]; });
			if (data.is_active === undefined) data.is_active = 0;
			this.run(HRRC + "save_policy", { data: JSON.stringify(data), reason: v.reason }, d, __("Policy saved – see the Change log")).then((np) => {
				if (this.view === "policies" && !this.q) this.render();
				this.open_policy(np.name);
			});
		});
	}

	delete_policy(p, pop) {
		this.ask_reason(__("Delete policy {0}?", [p.shift_name]), __("Delete"), (reason, d) =>
			this.run(HRRC + "delete_policy", { name: p.name, reason }, d, __("Policy deleted – see the Change log"), "orange").then(() => {
				if (pop) pop.hide();
				this.render();
			}), __("The policy is deleted for good. This is refused while any active employee has this shift as default shift."));
	}

	// ------------------------------------------------------------ Dept Heads (tree + popup)
	render_hierarchy($b) {
		const tok = this.tok;
		$b.append(`<h3 class="hrrc-h">${ico("users")}${__("Dept Heads")}</h3><p class="hrrc-lead">${__("Built from Employee → Dept Head Email, the same link the HRMS code uses. A head whose own head is another head is a sub Dept Head. Click a head to see details and add or remove team members. Only the Dept Head Email on Employee changes; every change needs a reason and is logged.")}</p>`);
		this.toolbar($b, [{ label: __("New Dept Head"), icon: "plus", primary: 1, disabled: !this.data.can_edit, fn: () => this.new_head() }]);
		frappe.call(HRRC + "get_hierarchy").then((res) => {
			if (!this.alive(tok)) return;
			const h = res.message, by = {};
			// a head without a linked Employee record comes back as an email – show it as a name (sunil.surana@… → Sunil Surana)
			h.heads.forEach((x) => { if (String(x.name).includes("@")) x.name = x.name.split("@")[0].split(/[._-]+/).filter(Boolean).map((w) => w[0].toUpperCase() + w.slice(1)).join(" "); });
			h.heads.forEach((x) => (by[x.parent] = (by[x.parent] || []).concat(x)));
			const total = (x) => x.team + (by[x.email] || []).reduce((a, c) => a + total(c), 0);
			const node = (x) => `<li><div class="hrrc-node" tabindex="0" data-e="${hx(x.email)}"><span class="av">${hx(x.name.split(/\s+/).map((w) => w[0]).slice(0, 2).join(""))}</span>
				<span class="nm"><b>${hx(x.name)}</b><div class="hrrc-small">${hx(x.designation)}${x.company ? " · " + hx(x.company) : ""}</div></span>
				<span class="cnt">${x.team}${by[x.email] ? `<div class="hrrc-small">${__("tree")} ${total(x)}</div>` : ""}</span></div>${by[x.email] ? `<ul>${by[x.email].map(node).join("")}</ul>` : ""}</li>`;
			const $g = $(`<div class="hrrc-card"><div class="hrrc-eyebrow">${__("{0} of {1} active employees have a Dept Head", [h.with_head, h.active])}</div>
				<ul class="hrrc-tree">${(by[""] || []).map(node).join("")}</ul>
				<div class="hrrc-result warn"><b>${__("No Dept Head")}: ${h.without_head.reduce((a, c) => a + c.n, 0)}</b><div class="hrrc-small">${h.without_head.map((x) => hx(x.company) + " " + x.n).join(" · ")}</div></div></div>`).appendTo($b);
			const open = (el) => {
				$g.find(".hrrc-node").removeClass("on");
				$(el).addClass("on");
				this.open_head(h.heads.find((y) => y.email === $(el).attr("data-e")), h, by, total);
			};
			$g.find(".hrrc-node").on("click", (ev) => open(ev.currentTarget)).on("keydown", (ev) => { if (ev.key === "Enter") open(ev.currentTarget); });
		});
	}

	open_head(x, h, by, total) {
		if (!x) return;
		const can = this.data.can_edit;
		let team = null;
		const proj = Object.entries(x.projects).map(([k, v]) => `${hx(k)} ${v}`).join(" · ");
		const subs = (by[x.email] || []).map((s) => `${hx(s.name)} (${s.team})`).join(", ") || __("none");
		const done = () => { d.hide(); this.render(); };
		const html = `${this.kv([
				[__("Dept Head email"), `<span class="hrrc-mono">${hx(x.email)}</span>`],
				[__("Designation"), hx(x.designation || "—")], [__("Company"), hx(x.company || "—")],
				[__("Reports to"), hx((h.heads.find((y) => y.email === x.parent) || {}).name || "—")],
				[__("Direct team"), `<span class="hrrc-data">${x.team}</span>`], [__("Whole tree"), `<span class="hrrc-data">${total(x)}</span>`],
				[__("Team by project"), proj || "—"], [__("Sub Dept Heads"), subs],
				[__("JEW roles"), x.roles.map((r) => `<span class="hrrc-tag">${hx(r)}</span>`).join("") || "—"],
			])}
			${x.powers.length ? `<div class="hrrc-eyebrow hrrc-sec">${__("Special today (site_config / Employee fields)")}</div><ul class="hrrc-list">${x.powers.map((p) => `<li>${hx(p)}</li>`).join("")}</ul>` : ""}
			<div class="hrrc-eyebrow hrrc-sec">${__("Direct team")}</div><div class="hrrc-team hrrc-small">${__("Loading…")}</div>`;
		const withTeam = (fn) => (team ? fn(team) : frappe.call({ method: HRRC + "get_head_team", args: { head_email: x.email } }).then((r) => fn((team = r.message || []))));
		const d = this.popup(x.name, html, [
			{ label: __("Add employees to this head"), primary: 1, disabled: !can, fn: () => this.add_to_head(x, done) },
			{ label: __("Remove employees from this head"), disabled: !can, fn: () => withTeam((t) => this.remove_from_head(x, t, done)) },
		]);
		withTeam((t) => {
			const $t = d.$wrapper.find(".hrrc-team").removeClass("hrrc-small").empty();
			this.list_table($t, [__("Employee"), __("Designation"), __("Project"), __("Company")], t, (e) => [
				`<b>${hx(e.employee_name)}</b> <span class="hrrc-mono hrrc-small">${hx(e.name)}</span>`, hx(e.designation || ""), hx(e.project || "—"), `<span class="hrrc-small">${hx(e.company)}</span>`,
			], (e) => { d.hide(); frappe.set_route("Form", "Employee", e.name); }, __("No direct team members."), true);
		});
	}

	// Link field + chosen list: returns [fields], fills `sel` with employee_email() records
	picker_fields(getD, sel) {
		const pending = new Set();
		const draw = () => {
			const d = getD(), $w = d.fields_dict.picked.$wrapper;
			$w.html(sel.length ? `<div class="hrrc-small">${__("{0} selected", [sel.length])}</div><div class="hrrc-chips">${sel.map((e, i) =>
				`<span class="hrrc-chip"><b>${hx(e.employee_name)}</b> <span class="hrrc-mono">${hx(e.name)}</span>${e.custom_dept_head_email ? ` <span class="hrrc-small">${__("now under")} ${hx(e.custom_dept_head_email)}</span>` : ""}<button type="button" data-rm="${i}" title="${__("Remove")}">${ico("close")}</button></span>`).join("")}</div>`
				: `<div class="hrrc-small">${__("No employees selected yet. Pick them one by one above.")}</div>`);
			$w.find("[data-rm]").on("click", (e) => { sel.splice(+$(e.currentTarget).attr("data-rm"), 1); draw(); });
		};
		return [
			{ fieldtype: "Link", fieldname: "pick", label: __("Add employee"), options: "Employee", get_query: () => ({ filters: { status: "Active" } }),
				description: __("Pick an employee; repeat to add more."),
				change: () => {
					const d = getD(), v = d.get_value("pick");
					if (!v) return;
					d.set_value("pick", "");
					if (pending.has(v) || sel.some((e) => e.name === v)) return;
					pending.add(v);
					frappe.call({ method: HRRC + "employee_email", args: { employee: v } }).then((res) => { pending.delete(v); sel.push(res.message); draw(); });
				} },
			{ fieldtype: "HTML", fieldname: "picked", options: `<div class="hrrc-small">${__("No employees selected yet. Pick them one by one above.")}</div>` },
		];
	}

	add_to_head(x, after) {
		const sel = [];
		const d = this.form(__("Add employees to {0}", [x.name]), [
			{ fieldtype: "HTML", options: `<div class="hrrc-small hrrc-note">${__("Each selected employee's Dept Head Email becomes {0}. Nothing else on the Employee changes.", [`<b>${hx(x.email)}</b>`])}</div>` },
			...this.picker_fields(() => d, sel),
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 },
		], __("Add to team"), (v) => {
			if (!sel.length) return frappe.msgprint(__("Pick at least one employee."));
			this.run(HRRC + "set_dept_head", { employees: JSON.stringify(sel.map((e) => e.name)), head_email: x.email, reason: v.reason }, d)
				.then((m) => { frappe.show_alert({ message: __("{0} employees now report to {1}", [m.changed, x.name]), indicator: "green" }); after(); });
		});
	}

	remove_from_head(x, team, after) {
		if (!team.length) return frappe.msgprint(__("{0} has no direct team members.", [x.name]));
		const d = this.form(__("Remove employees from {0}", [x.name]), [
			{ fieldtype: "HTML", fieldname: "list" },
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 },
		], __("Remove from team"), (v) => {
			const ids = d.fields_dict.list.$wrapper.find("input[type=checkbox]:checked").map((i, el) => el.value).get();
			if (!ids.length) return frappe.msgprint(__("Tick at least one employee."));
			this.run(HRRC + "clear_dept_head", { employees: JSON.stringify(ids), head_email: x.email, reason: v.reason }, d)
				.then((m) => { frappe.show_alert({ message: __("{0} employees removed from {1}", [m.changed, x.name]), indicator: "orange" }); after(); });
		});
		const $w = d.fields_dict.list.$wrapper.html(`<div class="hrrc-small hrrc-note">${__("The Dept Head Email of each ticked employee is cleared. Nothing else on the Employee changes.")}</div>
			<div class="hrrc-search hrrc-filter">${ico("search")}<input type="search" placeholder="${__("Filter team")}"></div>
			<div class="hrrc-checklist">${team.map((e) => `<label data-q="${hx([e.employee_name, e.name, e.designation, e.project].join(" ").toLowerCase())}"><input type="checkbox" value="${hx(e.name)}">
				<span><b>${hx(e.employee_name)}</b> <span class="hrrc-mono hrrc-small">${hx(e.name)}</span><div class="hrrc-small">${hx(e.designation || "")}${e.project ? " · " + hx(e.project) : ""}</div></span></label>`).join("")}</div>`);
		$w.find(".hrrc-filter input").on("input", (e) => {
			const q = e.target.value.trim().toLowerCase();
			$w.find(".hrrc-checklist label").each((i, el) => $(el).toggle(!q || String($(el).attr("data-q")).includes(q)));
		});
	}

	new_head() {
		const sel = [];
		let head = null;
		const info = (html) => d.fields_dict.head_info.$wrapper.html(html);
		const d = this.form(__("New Dept Head"), [
			{ fieldtype: "Link", fieldname: "head_emp", label: __("Head (employee)"), options: "Employee", reqd: 1, get_query: () => ({ filters: { status: "Active" } }),
				change: () => {
					const v = d.get_value("head_emp");
					if (!v) { head = null; return info(""); }
					if (head && head.name === v) return;
					frappe.call({ method: HRRC + "employee_email", args: { employee: v } }).then((res) => {
						head = res.message;
						info(head.email ? `<span class="hrrc-tag ok">${__("Dept Head email")}: ${hx(head.email)}</span>`
							: `<span class="hrrc-tag err">${__("This employee has no User ID or Company Email. Set one on the Employee record first.")}</span>`);
					});
				} },
			{ fieldtype: "HTML", fieldname: "head_info" },
			{ fieldtype: "Section Break", label: __("Team") },
			{ fieldtype: "HTML", options: `<div class="hrrc-small hrrc-note">${__("A Dept Head appears in the tree once someone reports to them. The Dept Head Email of each picked employee becomes the head's email; nothing else on the Employee changes.")}</div>` },
			...this.picker_fields(() => d, sel),
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 },
		], __("Create Dept Head"), (v) => {
			if (!head || !head.email) return frappe.msgprint(__("Pick a head employee who has a User ID or Company Email."));
			if (!sel.length) return frappe.msgprint(__("Pick at least one team member."));
			this.run(HRRC + "set_dept_head", { employees: JSON.stringify(sel.map((e) => e.name)), head_email: head.email, reason: v.reason }, d)
				.then((m) => { frappe.show_alert({ message: __("{0} employees now report to {1}", [m.changed, head.employee_name]), indicator: "green" }); this.render(); });
		});
	}

	// ------------------------------------------------------------ change log (list view + popup)
	render_log($b) {
		const tok = this.tok;
		$b.append(`<h3 class="hrrc-h">${ico("list")}${__("Change log")}</h3><p class="hrrc-lead">${__("Every change made here, with who, when, scope and reason. Click an entry to see it in full. Entries cannot be edited.")}</p>`);
		frappe.call(HRRC + "get_change_log").then((res) => {
			if (!this.alive(tok)) return;
			const $c = $('<div class="hrrc-card"></div>').appendTo($b);
			this.list_table($c, [__("When"), __("Rule"), __("Applies to"), __("Old → new"), __("From"), __("Reason"), __("By")], res.message || [], (l) => [
				`<span class="hrrc-mono hrrc-small">${hx(frappe.datetime.str_to_user(l.creation))}</span>`,
				`${hx(l.rule_label)}<div class="hrrc-small">${hx(l.head)}${l.sub_head ? " → " + hx(l.sub_head) : ""}</div>`,
				`<span class="hrrc-small">${hx(l.scope)}</span>`,
				`<span class="hrrc-mono">${hx(short(l.old_value, 40))}</span> → <span class="hrrc-data">${hx(short(l.new_value, 40))}</span>`,
				`<span class="hrrc-mono">${hx(l.effective_from)}</span>`, `<span class="hrrc-small">${hx(short(l.reason, 80))}</span>`, `<span class="hrrc-small">${hx(l.owner)}</span>`,
			], (l) => this.open_log(l), __("No changes logged yet."), true);
		});
	}

	open_log(l) {
		const rule = this.rule_by_key(l.rule_key);
		this.popup(__("Change: {0}", [l.rule_label]), this.kv([
			[__("When"), `<span class="hrrc-mono">${hx(frappe.datetime.str_to_user(l.creation))}</span>`],
			[__("By"), hx(l.owner)],
			[__("Rule"), hx(l.rule_label)],
			[__("Key"), `<span class="hrrc-mono">${hx(l.rule_key)}</span>`],
			[__("Section"), hx(l.head || "—") + (l.sub_head ? " → " + hx(l.sub_head) : "")],
			[__("Applies to"), hx(l.scope || "—")],
			[__("Old value"), `<pre class="hrrc-pre">${hx(l.old_value || "—")}</pre>`],
			[__("New value"), `<pre class="hrrc-pre hrrc-data">${hx(l.new_value || "—")}</pre>`],
			[__("Effective from"), `<span class="hrrc-mono">${hx(l.effective_from || "—")}</span>`],
			[__("Reason"), `<pre class="hrrc-pre">${hx(l.reason || "—")}</pre>`],
			[__("Entry"), `<span class="hrrc-mono hrrc-small">${hx(l.name)}</span>`],
		]), rule ? [{ label: __("Open rule"), primary: 1, fn: (d) => { d.hide(); this.open_rule(l.rule_key); } }] : []);
	}
}
