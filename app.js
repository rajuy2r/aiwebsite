const views = {
  Overview: ["People at a glance", "Track attendance, leave and shift coverage in one workspace.", "Today's activity", "Activity", ["Present", "On leave", "Scheduled"], [
    ["Demo Editor", "Newsroom", "Checked in at 08:04", "Present"],
    ["Demo Producer", "Production", "Casual leave", "On leave"],
    ["Demo Operator", "Master Control", "Night shift · 23:00", "Scheduled"],
  ]],
  Attendance: ["Attendance", "Review check-ins and exceptions across broadcast teams.", "Attendance register", "Check-in", ["Present", "Late", "Missing"], [
    ["Demo Editor", "Newsroom", "08:04", "Present"],
    ["Demo Operator", "Master Control", "15:12", "Late"],
    ["Demo Producer", "Production", "—", "Missing"],
  ]],
  Leave: ["Leave", "Follow requests from submission through approval.", "Leave requests", "Request", ["Approved", "Pending", "Declined"], [
    ["Demo Producer", "Production", "Casual leave · 1 day", "Approved"],
    ["Demo Editor", "Newsroom", "Earned leave · 2 days", "Pending"],
  ]],
  Roster: ["Roster", "See coverage across morning, evening and overnight shifts.", "Shift assignments", "Shift", ["Confirmed", "Pending", "Day off"], [
    ["Demo Editor", "Newsroom", "Morning · 07:00–15:00", "Confirmed"],
    ["Demo Operator", "Master Control", "Night · 23:00–07:00 next day", "Confirmed"],
    ["Demo Producer", "Production", "Rostered day off", "Day off"],
  ]],
  Payroll: ["Payroll", "Review the payroll workflow by processing status.", "Payroll review", "Period", ["Draft", "In review", "Locked"], [
    ["Demo Producer", "Production", "November 2026", "Draft"],
    ["Demo Editor", "Newsroom", "November 2026", "In review"],
    ["Demo Operator", "Master Control", "November 2026", "Locked"],
  ]],
};

const byId = (id) => document.getElementById(id);
const search = byId("search");
const status = byId("status");
const theme = byId("theme");
let current = "Overview";
let visibleRows = [];

function renderRows() {
  const term = search.value.trim().toLowerCase();
  visibleRows = views[current][5].filter((row) =>
    (!status.value || row[3] === status.value) &&
    row.some((value) => value.toLowerCase().includes(term))
  );
  const body = byId("rows");
  body.replaceChildren();
  for (const row of visibleRows) {
    const tr = body.insertRow();
    row.forEach((value, index) => {
      const cell = tr.insertCell();
      if (index === 3) {
        const badge = document.createElement("span");
        badge.className = "pill";
        badge.textContent = value;
        cell.append(badge);
      } else {
        cell.textContent = value;
      }
    });
  }
  if (!visibleRows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = 4;
    cell.textContent = "No matching records.";
  }
  byId("count").textContent = visibleRows.length + (visibleRows.length === 1 ? " record" : " records");
  byId("export").disabled = visibleRows.length === 0;
}

function showView() {
  const name = Object.keys(views).find((key) => key.toLowerCase() === location.hash.slice(1));
  current = name || "Overview";
  const [title, description, tableTitle, detail, statuses, rows] = views[current];
  byId("crumb").textContent = current;
  byId("heading").textContent = title;
  byId("description").textContent = description;
  byId("table-title").textContent = tableTitle;
  byId("detail").textContent = detail;
  byId("jump").hidden = current !== "Overview";
  document.querySelectorAll("nav [data-view]").forEach((button) => {
    if (button.dataset.view === current) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  const metrics = byId("metrics");
  metrics.replaceChildren();
  for (const label of statuses) {
    const card = document.createElement("article");
    card.className = "glass metric enter";
    const amount = document.createElement("strong");
    amount.textContent = rows.filter((row) => row[3] === label).length;
    const caption = document.createElement("span");
    caption.textContent = label;
    card.append(amount, caption);
    metrics.append(card);
  }
  search.value = "";
  status.replaceChildren(new Option("All statuses", ""), ...statuses.map((label) => new Option(label, label)));
  renderRows();
}

function applyTheme(dark) {
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  theme.setAttribute("aria-pressed", String(dark));
  theme.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
}

document.querySelectorAll("[data-view]").forEach((button) => {
  button.addEventListener("click", () => { location.hash = button.dataset.view.toLowerCase(); });
});
window.addEventListener("hashchange", showView);
search.addEventListener("input", renderRows);
status.addEventListener("change", renderRows);
let savedTheme;
try { savedTheme = localStorage.getItem("channel-one-theme"); } catch {}
applyTheme(savedTheme ? savedTheme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);
theme.addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme !== "dark";
  applyTheme(dark);
  try { localStorage.setItem("channel-one-theme", dark ? "dark" : "light"); } catch {}
});

byId("export").addEventListener("click", () => {
  if (!visibleRows.length) return;
  const headers = ["Employee", "Department", views[current][3], "Status"];
  const csv = [headers, ...visibleRows].map((row) =>
    row.map((value) => '"' + value.replaceAll('"', '""') + '"').join(",")
  ).join("\r\n");
  const url = URL.createObjectURL(new Blob(["\uFEFF", csv], {type: "text/csv;charset=utf-8"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "channel-one-" + current.toLowerCase() + ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
showView();
