// todoist_tasks, Spectra list archetype. Zebra rows of open Todoist
// tasks: priority-coloured circle, content, due + project meta on the
// right. Overdue due-text goes accent-1 bold. "count" fragment = big
// due-count stat for tiny cells.

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// Todoist API priority: 4 = P1 (most urgent) … 1 = P4 (none).
const PRIO_COLOR = {
  4: "var(--accent-1)",
  3: "var(--accent-2)",
  2: "var(--accent-4)",
  1: "var(--text-muted)",
};

function dueLabel(it) {
  if (!it.due_date) return escapeHtml(it.due || "");
  const s = String(it.due || "");
  // Keep short natural strings ("today", "tomorrow"), else compact date.
  if (s && s.length <= 12 && !/^\d{4}-/.test(s)) return escapeHtml(s);
  const d = new Date(it.due_date + "T00:00:00");
  return isNaN(d) ? escapeHtml(s) : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const fragment = (ctx?.cell && ctx.cell.fragment) || "full";
  const opts = ctx?.cell?.options || {};
  const showProject = opts.show_project !== false;
  const showDue = opts.show_due !== false;
  const title = data.title || opts.title || "Todoist";
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="todoist_tasks">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>${escapeHtml(title)}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  const overdue = data.overdue_count ?? 0;
  const total = data.total ?? 0;

  if (fragment === "count") {
    const dueCount = opts.mode === "checklist" ? Math.max(0, total - (data.done ?? 0)) : total;
    const label = data.stale ? "last known" : overdue > 0 ? `${overdue} overdue` : "tasks due";
    shadow.innerHTML = `
      ${css}
      <style>
        .count-wrap { width:100%; height:100%; display:flex; flex-direction:column;
                      align-items:center; justify-content:center; gap:1cqmin;
                      container-type:size; }
        .count-num { font-size:38cqmin; font-weight:var(--fw-black); line-height:1;
                     font-variant-numeric:tabular-nums;
                     color:${overdue > 0 ? "var(--accent-1)" : "var(--text-primary)"}; }
        .count-label { font-size:9cqmin; letter-spacing:var(--ls-label);
                       text-transform:uppercase; color:var(--text-secondary);
                       font-weight:var(--fw-bold); }
      </style>
      <div class="w" data-widget="todoist_tasks">
        <div class="count-wrap">
          <div class="count-num">${escapeHtml(dueCount)}</div>
          <div class="count-label">${escapeHtml(label)}</div>
        </div>
      </div>`;
    return;
  }

  if (opts.mode === "checklist") {
    const rows = (data.rows || []).map((row, index) => {
      const target = row.ref ? ` data-widget-row="${escapeHtml(row.ref)}"` : "";
      const label = escapeHtml(row.title);
      return `<div class="list-row ${index % 2 ? "is-zebra" : ""}"${target}>
        <div class="list-lead">
          <span aria-hidden="true">${row.checked ? "☑" : "☐"}</span>
          <span class="list-title">${row.checked ? `<s>${label}</s>` : label}</span>
        </div>
      </div>`;
    }).join("");
    const done = Number(data.done) || 0;
    const progress = opts.progress !== false && total > 0
      ? `<progress aria-label="Completed tasks" value="${done}" max="${Number(total)}"></progress>`
      : "";
    shadow.innerHTML = `
      ${css}
      <style>progress { width: 100%; accent-color: var(--accent-3); }</style>
      <div class="w" data-widget="todoist_tasks">
        <div class="w-title"><h3>${escapeHtml(title)}</h3><span class="w-title-meta">${done} / ${Number(total)}</span></div>
        ${progress}
        <div class="w-body list-body">
          ${rows || (data.stale ? "" : '<p class="u-muted">No tasks today</p>')}
          ${data.stale ? '<p class="u-muted">Last available checklist</p>' : ""}
        </div>
      </div>`;
    return;
  }

  if (data.empty) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="todoist_tasks">
        <div class="w-title"><i class="ph-bold ph-checks" style="color:var(--accent-3)"></i><h3>${escapeHtml(title)}</h3></div>
        <div class="w-body" style="justify-content:center;align-items:center">
          <i class="ph-bold ph-check-circle" style="color:var(--accent-3);font-size:3em"></i>
          <p class="u-muted">All clear.</p>
        </div>
      </div>`;
    return;
  }

  const items = Array.isArray(data.items) ? data.items : [];
  const rows = items.map((it, i) => {
    const prio = PRIO_COLOR[it.priority] || PRIO_COLOR[1];
    const dueBits = [];
    if (showDue && (it.due || it.due_date)) {
      const style = it.overdue
        ? "color:var(--accent-1);font-weight:var(--fw-black)"
        : it.today ? "color:var(--text-primary);font-weight:var(--fw-bold)" : "";
      dueBits.push(`<span style="${style}">${dueLabel(it)}</span>`);
      if (it.recurring) dueBits.push(`<i class="ph-bold ph-repeat"></i>`);
    }
    if (showProject && it.project) dueBits.push(`<span class="u-muted">${escapeHtml(it.project)}</span>`);
    return `
      <div class="list-row ${i % 2 ? "is-zebra" : ""}">
        <div class="list-lead">
          <i class="ph-bold ph-circle" style="color:${prio}"></i>
          <span class="list-title">${escapeHtml(it.content)}</span>
        </div>
        ${dueBits.length ? `<span class="list-meta">${dueBits.join(" ")}</span>` : ""}
      </div>`;
  }).join("");

  const metaBits = [];
  if (overdue > 0) metaBits.push(`${overdue} OVERDUE`);
  metaBits.push(`${total} OPEN`);
  const more = total > (data.shown ?? items.length)
    ? `<div class="list-row"><span class="u-muted" style="font-size:var(--fs-caption)">+ ${total - (data.shown ?? items.length)} more</span></div>`
    : "";

  shadow.innerHTML = `
    ${css}
    <style>
      .list-meta { display:inline-flex; align-items:center; gap: var(--space-1);
                   font-size: var(--fs-caption); color: var(--text-secondary);
                   white-space: nowrap; flex: 0 0 auto; }
      .list-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    </style>
    <div class="w" data-widget="todoist_tasks">
      <div class="w-title">
        <i class="ph-bold ph-checks" style="color:${overdue > 0 ? "var(--accent-1)" : "var(--accent-3)"}"></i>
        <h3>${escapeHtml(title)}</h3>
        <span class="w-title-meta">${metaBits.join(" · ")}</span>
      </div>
      <div class="w-body list-body">${rows}${more}</div>
    </div>`;
}
