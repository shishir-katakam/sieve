const example = `Name,Email,Company,City
Aria Patel,ARIA@example.org,Linear,Pune
Zane Ellis,zane@example.org,Figma,London
Ira Rao,ira@example.org ,Notion,Mumbai
Leo Chen,leo.example.org,Vercel,Taipei
Mia Shah,mia@example.org,Stripe,Delhi
Ari Patel,aria@example.org,Linear,Pune
Nora Iyer,,Slack,Chennai
Sam Lee,sam@example.org,Framer,Seoul
Eli Wu,eli@example.org,Adobe,Austin
Riya Jain,riya@example.org,GitHub,Jaipur
Ivy Shah,ivy@example.org,Miro,Surat
Dev Ray,dev@example.org,GitLab,London`;
let flagged = new Map(),
  updates = new Map(),
  searchTimer;
let raw = example,
  name = "contacts.csv",
  delimiter = ",",
  inputFormat = "csv",
  uploadedBytes = 0,
  qualityOptions = { map_schema: true, date_order: "dmy", fuzzy_threshold: 0.86, missing: {}, mask_pii: false },
  engine = "minilm",
  policy = null,
  runs = [],
  plan = null,
  report = null,
  source = [],
  headers = [],
  tab = "Source",
  page = 0,
  ollama = false,
  dirty = false,
  adminPending = null,
  scheduledUploadId = "",
  version = 0;
const steps = {
  shape: "Check column count",
  case: "Lowercase email addresses",
  complete: "Hold incomplete records",
  email: "Check email format",
  unique: "Keep the first occurrence",
  trim: "Trim surrounding spaces",
  type_inference: "Infer column types",
  normalization: "Normalize values",
  outlier_detection: "Detect numeric outliers",
  fuzzy_duplicates: "Find fuzzy duplicates",
  missing_values: "Handle missing values",
  typed_rules: "Apply typed filters",
};
const bytes = (text) => new TextEncoder().encode(text).length;
function updateFile() {
  $("filename").textContent = name;
  $("bytes").textContent = (uploadedBytes || bytes(raw)).toLocaleString() + " bytes · " + inputFormat.toUpperCase();
}
function downloadBase64(filename, encoded, type) {
  const binary = atob(encoded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([bytes], { type }));
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
function clearSearch() {
  clearTimeout(searchTimer);
  $("rowSearch").value = "";
  $("rowTools").hidden = true;
  $("findRow").setAttribute("aria-expanded", "false");
}
function inspectSourceRow(id) {
  const record = source[id - 2];
  if (!record || !plan) return;
  const original = record.slice(1),
    held = flagged.get(id),
    proposed = updates.get(id) || original;
  const outcome = held
    ? "Held · " + held
    : updates.has(id)
      ? "Accepted · Updated"
      : "Accepted · Unchanged";
  const value = (v) =>
    v === undefined ? "<em>Missing column</em>" : v === "" ? "<em>Empty</em>" : esc(v);
  let fields = "";
  for (let i = 0; i < Math.max(headers.length, original.length); i++) {
    const changed = !held && original[i] !== proposed[i];
    fields +=
      '<div class="fieldDiff' +
      (changed ? " changed" : "") +
      '"><strong>' +
      esc(headers[i] || "Extra field " + (i + 1)) +
      "</strong>" +
      "<div><small>Original</small><div>" +
      value(original[i]) +
      "</div></div>" +
      (held
        ? ""
        : "<div><small>" +
          (report ? "Verified" : "Proposed") +
          "</small><div>" +
          value(proposed[i]) +
          "</div></div>") +
      "</div>";
  }
  modal(
    "Row " + id,
    '<div id="rowReview"><div class="between"><b>' +
      esc(outcome) +
      "</b><small>" +
      esc(name) +
      "</small></div>" +
      fields +
      "<p>" +
      (held
        ? "The held export keeps this original record as JSON."
        : "Exports add a leading apostrophe to cells that could run as spreadsheet formulas.") +
      "</p></div>",
    true,
  );
  if (!report && original.length === headers.length) {
    $("content").insertAdjacentHTML(
      "beforeend",
      btn("correct", "Correct a field", "square-pen", "outline"),
    );
    $("correct").onclick = () => fixField(id, original, held);
  }
  dialog.scrollTop = 0;
}
function fixField(id, original, held) {
  const first =
    held === "Invalid email" ? plan.profile.emails[0] : original.findIndex((v) => !v.trim());
  const options = headers
    .map((h, i) => '<option value="' + i + '">' + esc(h) + "</option>")
    .join("");
  modal(
    "Correct row " + id,
    '<label>Column<select id="correctColumn">' +
      options +
      "</select></label>" +
      '<label>New value<textarea maxlength="8192" id="correctValue" rows="4"></textarea></label>' +
      "<p>Only this working copy changes. Review the new plan before approving.</p>" +
      btn("recheck", "Apply and review", "refresh-cw", "primary"),
  );
  const sel = $("correctColumn"),
    field = $("correctValue");
  sel.value = String(Math.max(0, first ?? 0));
  sel.onchange = () => {
    field.value = original[Number(sel.value)];
  };
  sel.onchange();
  field.focus();
  field.select();
  $("recheck").onclick = () =>
    task(async () => {
      const previous = plan.ref;
      const column = Number(sel.value),
        value = field.value;
      const res = await api("amend", { raw, delimiter, format: inputFormat, goal: $("goal").value, quality_options: qualityOptions, ref: previous, record: id, column, value });
      if (plan?.ref !== previous) return;
      if (field.isConnected) dialog.close();
      replace(res.raw, name, delimiter, "csv", bytes(res.raw));
      await propose();
      if (!plan) return;
      page = Math.floor((id - 2) / 8);
      table();
      const target = document.querySelector('[data-record="' + id + '"]');
      target?.classList.add("corrected");
      target?.scrollIntoView({ block: "nearest", behavior: motion.matches ? "instant" : "smooth" });
      note(
        flagged.has(id)
          ? "Row " + id + " still held · " + flagged.get(id)
          : "Row " + id + " accepted in the new preview",
      );
    }, $("recheck"));
}
// Only the sandbox parses the file. Larger previews never run a second CSV parser here.
function table() {
  const rows = {
    Source: source,
    Accepted: report?.accepted || plan?.sample || [],
    Held: report?.rejected || plan?.issues || [],
  };
  const counts = { Source: plan?.profile.count, Accepted: plan?.kept, Held: plan?.held };
  const query = $("rowSearch").value.trim().toLowerCase();
  const arr = query
    ? rows[tab].filter((r) => r.some((x) => String(x).toLowerCase().includes(query)))
    : rows[tab];
  $("findRow").disabled = !plan;
  page = Math.max(0, Math.min(page, Math.ceil(arr.length / 8) - 1));
  const part = arr.slice(page * 8, page * 8 + 8);
  $("tabs").innerHTML = Object.keys(rows)
    .map(
      (k) =>
        `<button data-tab="${k}" class="${k === tab ? "active" : ""}" aria-pressed="${k === tab}">${k} <span class="num">${counts[k] ?? "–"}</span></button>`,
    )
    .join("");
  const columns = [
    "#",
    ...(tab === "Source" ? [] : [tab === "Held" ? "Reason" : "Status"]),
    ...headers,
  ];

  const cell = (x, j, row) => {
    if (j === 0)
      return (
        '<td><button class="rowNumber" aria-label="Inspect row ' +
        x +
        '" title="Inspect row ' +
        x +
        '">' +
        x +
        "</button></td>"
      );
    const issue =
      tab === "Source" &&
      j > 0 &&
      (x.trim() !== x || x === "" || (flagged.has(row[0]) && plan.profile.emails.includes(j - 1)));
    return `<td class="${issue ? "issue" : ""} ${x === "" ? "empty" : ""}" title="${esc(issue ? flagged.get(row[0]) || "Whitespace" : x)}">${x === "" ? "Empty" : esc(x)}</td>`;
  };
  $("table").innerHTML = part.length
    ? `<table><thead><tr>${columns.map((x) => "<th>" + esc(x) + "</th>").join("")}</tr></thead><tbody>${part.map((row) => '<tr data-record="' + row[0] + '">' + row.map((x, j) => cell(x, j, row)).join("") + "</tr>").join("")}</tbody></table>`
    : '<p style="padding:28px">' +
      (query
        ? "No rows match this search."
        : plan
          ? "No rows in this view."
          : "Run a plan to preview your file.") +
      "</p>";
  $("page").textContent = part.length
    ? (report || tab === "Source" ? "Rows " : "Preview ") +
      (page * 8 + 1) +
      "–" +
      (page * 8 + part.length) +
      " of " +
      arr.length
    : "0 rows";
  $("prev").disabled = page === 0;
  $("next").disabled = (page + 1) * 8 >= arr.length;
  $("table").scrollTop = 0;
  $("table").scrollLeft = 0;
}
function invalidate() {
  version++;
  dirty = true;
  plan = report = null;
  source = [];
  flagged.clear();
  updates.clear();
  clearSearch();
  headers = [];
  page = 0;
  tab = "Source";
  $("report").innerHTML = "<p>Replan to preview the current input.</p>";
  $("actions").replaceChildren();
  table();
  updateFile();
}
function draw() {
  updateFile();
  table();
  $("model").textContent = policy
    ? "Manual policy"
    : engine === "ollama"
      ? "Ollama"
      : "MiniLM · Local";
  const job = report || plan;
  $("report").innerHTML =
    `<small class="mono">${report ? "VERIFIED OUTPUT" : "PROPOSED PLAN"} · ${esc(plan.policy.strategy.toUpperCase())}</small>` +
    (plan.model_policy &&
    (plan.model_policy.strategy !== plan.policy.strategy ||
      plan.model_policy.dedup !== plan.policy.dedup)
      ? '<p role="status">Applied your explicit rules. Ollama suggested ' +
        esc(plan.model_policy.strategy) +
        " with " +
        esc(plan.model_policy.dedup) +
        " deduplication. Review the adjusted steps below.</p>"
      : "") +
    job.trace
      .map(
        (t, i) =>
          `<div class="row step" style="animation-delay:${i * 48}ms">${ic(report ? "circle-check" : "circle-dashed")} ${t.tool === "unique" && plan.policy.dedup === "email" ? "Deduplicate by email" : steps[t.tool]}<span title="Rows affected" class="num">${t.affected}</span></div>`,
      )
      .join("") +
    `<div class="stats">${["kept", "changed", "held"].map((k, i) => `<div><strong class="${i === 2 ? "amber" : ""}">${job[k]}</strong><small>${["Accepted", "Updated", "Held"][i]}</small></div>`).join("")}</div>`;
  if (job.kept + job.held) {
    const bar = document.createElement("div");
    bar.className = "split";
    bar.setAttribute("aria-hidden", "true");
    for (const count of [job.kept, job.held]) {
      const segment = document.createElement("i");
      segment.style.flex = String(count);
      segment.hidden = !count;
      bar.append(segment);
    }
    $("report").append(bar);
  }
  if (report) {
    $("actions").innerHTML =
      btn("clean", "Download accepted CSV", "download", "primary") +
      btn("xlsx", "Export Excel workbook", "file-spreadsheet") +
      btn("jsonExport", "Export JSON", "braces") +
      btn("sqlExport", "Export SQL inserts", "database") +
      btn("pdfExport", "Download quality report PDF", "file-text") +
      btn("held", "Download held rows", "file-warning") +
      btn("audit", "Save audit record", "receipt-text", "") +
      `<small>Verified in ${report.audit.ms} ms · SHA-256 ${report.fingerprint.slice(0, 10)}…</small>` +
      (report.quality?.summary?.pii_masked ? "<small>PII was masked in all accepted-data exports.</small>" : "");
    $("clean").onclick = () => download("accepted.csv", report.clean, "text/csv");
    $("held").onclick = () => download("held.csv", report.rejects, "text/csv");
    $("xlsx").onclick = () => downloadBase64("accepted.xlsx", report.exports.xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    $("jsonExport").onclick = () => download("accepted.json", report.exports.json, "application/json");
    $("sqlExport").onclick = () => download("accepted.sql", report.exports.sql, "text/plain");
    $("pdfExport").onclick = () => downloadBase64("data-quality-report.pdf", report.exports.report_pdf, "application/pdf");
    $("audit").onclick = () =>
      download("audit.json", JSON.stringify({ ...report.audit, quality: report.quality }, null, 2), "application/json");
  } else {
    $("actions").innerHTML =
      btn("approve", "Approve & run", "play", "primary") +
      "<small>Review the preview first. Approval expires in 10 min.</small>";
    if (account?.role === "member") {
      $("actions").innerHTML = "<p>Your review is saved and waiting for a workspace administrator to approve the export.</p><small>Members can upload and prepare previews; only administrators can approve exports.</small>";
    } else $("approve").onclick = () =>
      task(async () => {
        const v = version;
        const j = await api("approve", { raw, delimiter, format: inputFormat, goal: $("goal").value, quality_options: qualityOptions, ref: plan.ref });
        if (v !== version) return;
        report = j;
        adminPending = null;
        plan.sample = [];
        plan.issues = [];
        clearSearch();
        runs = j.runs;
        page = 0;
        tab = "Accepted";
        draw();
        note("Verified against the reviewed preview");
      }, $("approve"));
  }
}
async function propose(autoDefault = false) {
  const v = version;
  $("model").textContent = "Profiling…";
  try {
    const p = await api("plan", { raw, delimiter, format: inputFormat, quality_options: qualityOptions, goal: $("goal").value, engine, policy });
    if (v !== version) return;
    plan = p;
    clearSearch();
    report = null;
    dirty = false;
    tab = "Source";
    page = 0;
    headers = p.profile.header;
    source = p.profile.sample.map((r, i) => [i + 2, ...r]);
    flagged = new Map(p.review.held);
    const changes = (updates = new Map(p.review.changes));
    p.sample = [];
    p.issues = [];
    p.profile.sample.forEach((row, i) => {
      const id = i + 2;
      if (flagged.has(id)) p.issues.push([id, flagged.get(id), ...row]);
      else p.sample.push([id, changes.has(id) ? "Updated" : "Clean", ...(changes.get(id) || row)]);
    });
    delete p.review;
    delete p.profile.sample;
    draw();
  } catch (e) {
    if (v !== version) return;
    if (
      autoDefault &&
      e.status === 422 &&
      e.message.startsWith("This policy needs a column named Email.")
    ) {
      $("goal").value = "Clean the entire spreadsheet. Hold duplicates and incomplete records.";
      return propose();
    }
    invalidate();
    $("model").textContent = "Plan unavailable";
    throw e;
  }
}
function replace(text, filename, delim, fmt = "csv", originalBytes = 0) {
  if (!text || bytes(text) > 1000000) throw Error("Choose a nonempty file up to the encoded upload limit.");
  raw = text;
  name = filename;
  delimiter = delim;
  inputFormat = fmt;
  uploadedBytes = originalBytes || bytes(text);
  invalidate();
}
async function load(f) {
  if (!f) return;
  if (f.size > 500000) throw Error("Maximum file size is 500,000 bytes.");
  const lower = f.name.toLowerCase();
  const fmt = lower.endsWith(".xlsx") ? "xlsx" : lower.endsWith(".json") ? "json" : "csv";
  let decoded;
  if (fmt === "xlsx") {
    const data = new Uint8Array(await f.arrayBuffer());
    let binary = "";
    for (let i = 0; i < data.length; i += 0x8000)
      binary += String.fromCharCode(...data.subarray(i, i + 0x8000));
    decoded = btoa(binary);
  } else {
    try {
      decoded = new TextDecoder("utf-8", { fatal: true }).decode(await f.arrayBuffer()).replace(/^\uFEFF/, "");
    } catch {
      throw Error("This file could not be read as UTF-8.");
    }
  }
  replace(decoded, f.name, lower.endsWith(".tsv") ? "\t" : ",", fmt, f.size);
  if (scheduledUploadId) await queueScheduledFile();
  else if (adminPending) await reviewPendingFile();
  else await propose(!policy && engine === "minilm" && $("goal").value === $("goal").defaultValue);
}
function settings() {
  const inferred = plan?.quality?.types || {};
  const missingFields = Object.keys(inferred).map((h) =>
    `<label>${esc(h)} <small>(${esc(inferred[h])})</small><select data-missing="${esc(h)}"><option value="leave">Leave blank</option><option value="review">Hold for review</option><option value="mean">Fill with mean</option><option value="median">Fill with median</option><option value="mode">Fill with mode</option><option value="unknown">Fill with Unknown</option></select></label>`
  ).join("");
  const schemaMapping = Object.entries(plan?.quality?.schema_mapping || {})
    .filter(([source, target]) => source !== target)
    .map(([source, target]) => `<div class="between"><small>${esc(source)}</small><strong>→ ${esc(target)}</strong></div>`)
    .join("");
  const typedRules = (plan?.quality?.typed_rules || []).map((rule) => {
    const verb = rule.op === "lt" ? "below" : rule.op === "gt" ? "above" : "equals";
    return `<div><small>Hold rows where <strong>${esc(rule.column)}</strong> is ${verb} <strong>${esc(rule.value)}</strong></small><small>Typed operation: ${esc(rule.op)}</small></div>`;
  }).join("");
  modal(
    "Agent settings",
    `<label>Planner<select id="engine"><option value="minilm">MiniLM · local inference</option>${ollama ? '<option value="ollama">Ollama · configured server</option>' : ""}<option value="manual">Choose rules manually</option></select></label>
 <label>Cleaning policy<select id="strategy"><option value="strict">Strict · require every field</option><option value="contacts">Contacts · validate and normalize emails</option><option value="preserve">Preserve · allow missing values</option><option value="minimal">Minimal · trim and check width</option></select></label>
 <label>Deduplication<select id="dedup"><option value="full">Exact rows</option><option value="email">Email addresses</option><option value="none">Keep duplicates</option></select></label>
 <hr><h3>Data quality</h3>
 <label><input id="mapSchema" type="checkbox"> Standardize column names (E-Mail ID → email)</label>
 <label>Date interpretation<select id="dateOrder"><option value="dmy">Day / month / year</option><option value="mdy">Month / day / year</option></select></label>
 <label><input id="maskPii" type="checkbox"> Mask Aadhaar, PAN, phone and email in exports</label>
 <h4>Detected header mapping</h4>${schemaMapping || "<small>No header renames were needed.</small>"}
 <h4>Compiled instruction rules</h4>${typedRules || "<small>No custom row predicates were extracted from this instruction.</small>"}
 <h4>Missing values by column</h4>${missingFields || "<small>Run a plan to infer column types and configure missing-value strategies.</small>"}
 <p>Mean and median apply only to numeric columns. Outliers, malformed dates and invalid phones are held for review. Natural-language row filters are compiled to typed rules.</p>
 <p>Manual rules override the instruction. Ollama receives only your instruction and aggregate column statistics.</p>
 ${btn("apply", "Apply and replan", "check", "primary")}`,
  );
  $("engine").value = policy ? "manual" : engine;
  $("strategy").value = plan?.policy.strategy || "strict";
  $("dedup").value = plan?.policy.dedup || "full";
  $("mapSchema").checked = qualityOptions.map_schema !== false;
  $("dateOrder").value = qualityOptions.date_order || "dmy";
  $("maskPii").checked = !!qualityOptions.mask_pii;
  document.querySelectorAll("[data-missing]").forEach((el) => {
    el.value = qualityOptions.missing?.[el.dataset.missing] || "leave";
  });
  $("engine").onchange = () => {
    $("strategy").disabled = $("dedup").disabled = $("engine").value !== "manual";
  };
  $("engine").onchange();
  $("apply").onclick = () =>
    task(async () => {
      engine = $("engine").value;
      policy = null;
      if (engine === "manual") {
        policy = { strategy: $("strategy").value, dedup: $("dedup").value };
        engine = "minilm";
      }
      qualityOptions = {
        ...qualityOptions,
        map_schema: $("mapSchema").checked,
        date_order: $("dateOrder").value,
        mask_pii: $("maskPii").checked,
        missing: Object.fromEntries([...document.querySelectorAll("[data-missing]")].map(el => [el.dataset.missing, el.value])),
      };
      $("goal").disabled = !!policy;
      dialog.close();
      invalidate();
      await propose();
    });
}

async function reviewPendingFile() {
  const pending = adminPending;
  if (!pending) return;
  const preview = await api("review", { raw, ref: pending.ref });
  plan = preview;
  report = null;
  headers = preview.profile.header;
  source = preview.profile.sample.map((row, i) => [i + 2, ...row]);
  flagged = new Map(preview.review.held);
  updates = new Map(preview.review.changes);
  plan.sample = [];
  plan.issues = [];
  preview.profile.sample.forEach((row, i) => {
    const id = i + 2;
    if (flagged.has(id)) plan.issues.push([id, flagged.get(id), ...row]);
    else plan.sample.push([
      id,
      updates.has(id) ? "Updated" : "Clean",
      ...(updates.get(id) || row),
    ]);
  });
  delete plan.review;
  delete plan.profile.sample;
  clearSearch();
  tab = "Source";
  page = 0;
  draw();
  note("Member preview loaded. Inspect accepted and held rows before approving.");
}
async function showPendingReviews() {
  const data = await api("pending");
  const list = data.pending || [];
  modal(
    "Pending administrator reviews",
    list.length ? list.map((p, i) =>
      `<div class="between"><div><strong>${esc(p.owner)} · ${esc(p.format.toUpperCase())}</strong><p>${esc(p.policy.strategy)} · ${esc(p.policy.dedup)} · expires ${new Date(p.expires * 1000).toLocaleTimeString()}</p><small>${esc(p.goal)}</small>${p.reviewed_by ? `<small>In review by ${esc(p.reviewed_by)}</small>` : ""}</div><button data-pending="${i}" class="outline">Review file</button></div>`
    ).join("") : "<p>No pending approvals.</p>",
    true
  );
  $("content").querySelectorAll("[data-pending]").forEach((button) => {
    button.onclick = () => {
      adminPending = list[Number(button.dataset.pending)];
      dialog.close();
      note("Select the exact original file uploaded by " + adminPending.owner + " to approve this review.");
      $("file").click();
    };
  });
}

async function queueScheduledFile() {
  const id = scheduledUploadId;
  if (!id) return;
  const result = await api("scheduled_upload", {
    schedule_id: id, raw, format: inputFormat, delimiter,
    filename: name, store_ack: true
  });
  scheduledUploadId = "";
  note("File queued for the next weekly run. The original is stored temporarily until processing.");
  await showSchedules();
}
async function showSchedules() {
  const pair = await Promise.all([api("schedules"), api("schedule_files")]);
  const schedules = pair[0].schedules || [];
  const files = pair[1].files || [];
  const scheduleMarkup = schedules.length ? schedules.map((s) => {
    let html = '<div class="between"><div><strong>' + esc(s.name) +
      '</strong><p>' + esc(s.owner) + ' · ' + esc(s.policy.strategy) + ' / ' +
      esc(s.policy.dedup) + '</p><small>Next run: ' +
      new Date(s.next_run * 1000).toLocaleString() + ' · ' + s.queued +
      ' queued</small></div><div class="row"><button data-queue="' + esc(s.id) +
      '" class="outline">Queue file</button>';
    if (account?.role === "admin")
      html += '<button data-delete-schedule="' + esc(s.id) +
        '" class="iconbtn" aria-label="Delete weekly policy">' + ic("trash-2") + '</button>';
    return html + '</div></div>';
  }).join("") : "<p>No weekly policies are configured.</p>";
  const fileMarkup = files.length ? "<h3>Your queued uploads</h3>" + files.slice(0,10).map(f =>
    '<div class="between"><div><strong>' + esc(f.filename) + '</strong><p>' +
    new Date(f.created * 1000).toLocaleString() + '</p><small>' + esc(f.state) +
    (f.report?.error ? ' · ' + esc(f.report.error) : '') + '</small></div></div>'
  ).join("") : "";
  const createMarkup = account?.role === "admin" && plan
    ? '<hr><h3>Create a weekly policy from the reviewed plan</h3><label>Policy name<input id="scheduleName" maxlength="80" value="Weekly ' +
      esc(plan.policy.strategy) + ' cleaning"></label>' +
      btn("createSchedule","Create weekly policy","calendar-clock","primary")
    : account?.role === "admin"
      ? "<small>Create a preview first, then you can save its policy as a weekly schedule.</small>"
      : "";
  modal("Weekly cleaning policies", scheduleMarkup + fileMarkup + createMarkup, true);
  $("content").querySelectorAll("[data-queue]").forEach(button => {
    button.onclick = () => {
      const id = button.dataset.queue;
      modal(
        "Queue a file for weekly cleaning",
        "<p>The upload will be stored on this Sieve server until the next scheduled run. It is removed from the queue after processing. Do not queue sensitive files unless you are comfortable with this storage.</p><label><input type='checkbox' id='storeAck'> I understand and consent to temporary server-side storage.</label>" +
          btn("selectScheduledFile","Choose file","upload","primary"),
        false
      );
      $("selectScheduledFile").onclick = () => {
        if (!$("storeAck").checked) {
          note("Confirm temporary server storage before selecting a file.");
          return;
        }
        scheduledUploadId = id;
        dialog.close();
        $("file").click();
      };
    };
  });
  $("content").querySelectorAll("[data-delete-schedule]").forEach(button => {
    button.onclick = () => task(async () => {
      await api("delete_schedule", { schedule_id: button.dataset.deleteSchedule });
      await showSchedules();
    }, button);
  });
  if ($("createSchedule")) $("createSchedule").onclick = () => task(async () => {
    const name = $("scheduleName").value.trim();
    if (!name) throw Error("Enter a name for this weekly policy.");
    const created = await api("schedule", {
      schedule_name: name, goal: $("goal").value,
      policy: plan.policy, quality_options: qualityOptions
    });
    note("Weekly policy created. First run: " + new Date(created.next_run * 1000).toLocaleString());
    await showSchedules();
  }, $("createSchedule"));
}

async function showVersions() {
  const data = await api("versions");
  const versions = data.versions || [];
  modal(
    "Cleaned dataset versions",
    versions.length ? versions.map((v, i) =>
      `<div class="between"><div><strong>${esc(v.filename)}</strong><p>${new Date(v.created * 1000).toLocaleString()}</p><small>${v.summary.kept ?? "—"} accepted · ${v.summary.held ?? "—"} held</small></div><button data-version="${esc(v.id)}" class="outline">Rollback</button></div>`
    ).join("") : "<p>Approved datasets are saved here. Rollback downloads a prior accepted CSV as a new copy.</p>",
    true
  );
  $("content").querySelectorAll("[data-version]").forEach((button) => {
    button.onclick = () => task(async () => {
      const restored = await api("rollback", { ref: button.dataset.version });
      download(restored.filename.replace(/[^a-zA-Z0-9._-]/g, "_"), restored.clean, "text/csv");
      dialog.close();
      note("Previous version restored as a download. Your current file was not overwritten.");
    }, button);
  });
}

function artwork() {
  const cv = $("dots"),
    c = cv.getContext("2d");
  let visible = true;
  let last = 0,
    f = 0,
    frame = 0;
  function draw(t) {
    cancelAnimationFrame(frame);
    if (!visible || document.hidden) return;
    if (!motion.matches) frame = requestAnimationFrame(draw);
    if (!motion.matches && t - last < 1000 / 64) return;
    if (!motion.matches) f += Math.min(45, t - last) * (working ? 0.002 : 0.00033);
    last = t;
    const w = cv.clientWidth,
      h = cv.clientHeight,
      d = Math.min(2, devicePixelRatio);
    if (cv.width !== Math.round(w * d) || cv.height !== Math.round(h * d)) {
      cv.width = Math.round(w * d);
      cv.height = Math.round(h * d);
      c.setTransform(d, 0, 0, d, 0, 0);
    }
    c.clearRect(0, 0, w, h);
    // A fan of two paths. The sheets open when the user previews a new plan.
    const theta = .5+.5*Math.sin(f*3);
    const narrow = w/h<1.8;
    c.save();
    c.translate(w*.51,h*.46);
    const scale = Math.min(w/480,h/165);
    c.scale(scale,scale);
    const count = narrow ? 23 : 38;
    for(let i=0; i<count; i++){
      const u = i/(count-1);
      const a = u*Math.PI*1.32+f*.9;
      const x = (u-.5)*382;
      const y = 21*Math.cos(a*1.65) + (u-.5)*14;
      const bend = .36*Math.sin(a) -.24;
      c.save();
      c.translate(x,y);c.rotate(bend);
      const depth = 10+24*(.5+.5*Math.cos(a));
      const tall = 36+15*Math.sin(a+.6)+7*theta;
      const tint = u<.44 ? ["#202a27","#75817b"] : ["#ff4205","#ffad60"];
      const grad=c.createLinearGradient(-depth,-tall,depth,tall);
      grad.addColorStop(0,tint[1]);grad.addColorStop(.48,tint[0]);grad.addColorStop(1,tint[1]);
      c.fillStyle = grad; c.strokeStyle="#fff9"; c.lineWidth=1;
      c.beginPath();c.moveTo(-depth,-tall+14);c.lineTo(depth,-tall-10);
      c.lineTo(depth,tall-14);c.lineTo(-depth,tall+10);c.closePath();
      c.globalAlpha=.86;c.fill();c.globalAlpha=.7;c.stroke();c.restore();
    }
    c.restore();
  }
  document.addEventListener("visibilitychange", () => draw(performance.now()));
  motion.addEventListener("change", () => draw(performance.now() + 60));
  new IntersectionObserver(([e]) => {
    visible = e.isIntersecting;
    draw(performance.now() + 60);
  }).observe(cv);
  new ResizeObserver(() => draw(performance.now() + 60)).observe(cv);
}
async function init() {
  artwork();
  const state = await api("list");
  runs = state.runs;
  ollama = state.ollama;
  $("pending").hidden = state.role !== "admin";
  $("pending").onclick = () => task(showPendingReviews);
  $("versions").onclick = () => task(showVersions);
  $("weekly").onclick = () => task(showSchedules);
  $("table").onclick = (e) => {
    const row = e.target.closest("tr[data-record]");
    if (row && window.getSelection()?.isCollapsed !== false)
      inspectSourceRow(Number(row.dataset.record));
  };
  $("findRow").onclick = () => {
    if (!$("rowTools").hidden) {
      clearSearch();
      page = 0;
      table();
      return;
    }
    $("rowTools").hidden = false;
    $("findRow").setAttribute("aria-expanded", "true");
    $("rowSearch").focus();
  };
  $("clearSearch").onclick = () => {
    clearSearch();
    page = 0;
    table();
    $("findRow").focus();
  };
  $("rowSearch").oninput = () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      page = 0;
      table();
    }, 125);
  };
  $("rowSearch").onkeydown = (e) => {
    if (e.key === "Escape") $("clearSearch").click();
  };
  $("tabs").onclick = (e) => {
    const t = e.target.closest("[data-tab]");
    if (t) {
      tab = t.dataset.tab;
      page = 0;
      table();
    }
  };
  $("prev").onclick = () => {
    page--;
    table();
  };
  $("next").onclick = () => {
    page++;
    table();
  };
  $("runs").onclick = () =>
    modal(
      "Run history",
      runs.length
        ? runs
            .map(
              (r, i) =>
                `<div class="between"><div><strong>${r.kept} accepted · ${r.held} held</strong><p>${esc(r.policy.strategy)} · ${new Date(r.at * 1000).toLocaleString()}</p></div><button data-log="${i}" aria-label="Download audit record">${ic("download")}</button></div>`,
            )
            .join("")
        : "<p>Approved runs appear here. Files are held only in the current page.</p>",
    );
  $("content").addEventListener("click", (e) => {
    const b = e.target.closest("[data-log]");
    if (b)
      download("audit.json", JSON.stringify(runs[+b.dataset.log], null, 2), "application/json");
  });
  $("edit").onclick = () => {
    modal(
      "Edit source",
      `<label>Delimiter<select id="delimiter"><option value=",">Comma</option><option value=";">Semicolon</option><option value="tab">Tab</option></select></label><label>CSV with header<textarea id="raw" rows="12" spellcheck="false"></textarea></label>${btn("update", "Preview changes", "check", "primary")}`,
      true,
    );
    $("delimiter").value = delimiter === "\t" ? "tab" : delimiter;
    $("raw").value = raw;
    $("update").onclick = () =>
      task(async () => {
        replace(
          $("raw").value,
          "edited.csv",
          $("delimiter").value === "tab" ? "\t" : $("delimiter").value,
        );
        dialog.close();
        await propose();
      });
  };
  $("config").onclick = settings;
  $("goal").oninput = () => {
    if (!dirty) invalidate();
    else version++;
  };
  $("plan").onclick = () => task(propose, $("plan"));
  $("help").onclick = () =>
    modal(
      "How it works",
      "<p>Import CSV, JSON or Excel (.xlsx) files up to 500 KB with up to 10,000 rows and 50 unique headers. Use Edit to paste CSV or change the delimiter.</p><p>Dates, phones, numeric fields, city/name formatting, fuzzy duplicates and IQR outliers are reviewed before export. Column types are inferred and missing values can be configured per column.</p><p>The agent selects from bounded tools. Tap a row to compare original and proposed fields. Find searches the selected tab. Review the steps and affected counts, then approve the exact file. The isolated worker repeats the plan and checks both exports against the preview.</p><p>Blank values, email case and duplicates depend on your selected policy. Held rows retain the original fields as JSON. Spreadsheet formula prefixes, including minus signs, are escaped as text. Keep your original file.</p>",
    );
  $("upload").onclick = () => $("file").click();
  $("file").onchange = (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    task(() => load(f));
  };
  $("sample").onclick = () =>
    task(async () => {
      replace(example, "contacts.csv", ",");
      $("goal").value = $("goal").defaultValue;
      $("goal").disabled = false;
      engine = "minilm";
      policy = null;
      await propose();
    });
  $("drop").ondragover = (e) => {
    e.preventDefault();
    $("drop").classList.add("drag");
  };
  $("drop").ondragleave = () => $("drop").classList.remove("drag");
  $("drop").ondrop = (e) => {
    e.preventDefault();
    $("drop").classList.remove("drag");
    task(() => load(e.dataTransfer.files[0]));
  };
  if (!account.guest) {
    raw = "";
    name = "Choose a file";
    invalidate();
    $("goal").value = "Clean the entire spreadsheet.";
  } else await task(propose);
}
boot();
