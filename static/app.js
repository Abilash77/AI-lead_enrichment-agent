"use strict";

const $ = (id) => document.getElementById(id);
const examples = ["postman.com", "supabase.com", "vapi.ai"];
const isPages = document.documentElement.dataset.deployment === "pages";
const baseURL = document.querySelector('meta[name="api-base"]').content.replace(/\/$/, "");
const apiURL = (path) => baseURL + path;
const stageLabels = {
  queued: "Waiting to start", crawling: "Crawling public pages",
  extracting: "Extracting and checking findings", complete: "Complete",
  partial: "Partial results", failed: "Failed",
};
let fields = 0;
let capacity = 3;
let working = false;
let enabled = false;
let completedJob = null;

function element(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
}

function status(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}

function updateInputs() {
  const rows = [...$("domains").children];
  rows.forEach((row, index) => {
    row.querySelector("label").textContent = `Company domain ${index + 1}`;
    row.querySelector("button").disabled = working || rows.length === 1;
    row.querySelector("input").disabled = working;
  });
  $("add").disabled = working || rows.length >= capacity;
  $("run").disabled = working || !enabled;
  $("token").disabled = working;
  for (const button of $("examples").children) {
    const alreadyEntered = rows.some((row) => row.querySelector("input").value.trim().toLowerCase() === button.textContent);
    const hasEmpty = rows.some((row) => !row.querySelector("input").value.trim());
    button.disabled = working || alreadyEntered || (rows.length >= capacity && !hasEmpty);
  }
}

function addDomain(value = "") {
  const row = element("div");
  row.className = "domain-field";
  const label = element("label");
  const rowControls = element("div");
  rowControls.className = "domain-controls";
  const input = element("input");
  input.id = `domain-${++fields}`;
  label.htmlFor = input.id;
  input.required = true;
  input.maxLength = 253;
  input.placeholder = "company.com";
  input.value = value;
  input.spellcheck = false;
  input.addEventListener("input", updateInputs);
  const remove = element("button", "Remove");
  remove.type = "button";
  remove.className = "secondary";
  remove.onclick = () => {
    row.remove();
    updateInputs();
    $("domains").querySelector("input").focus();
  };
  rowControls.append(input, remove);
  row.append(label, rowControls);
  $("domains").append(row);
  updateInputs();
  return input;
}

function showExamples(domains) {
  $("examples").replaceChildren();
  for (const domain of domains) {
    const button = element("button", domain);
    button.type = "button";
    button.className = "secondary";
    button.onclick = () => {
      const empty = [...$("domains").querySelectorAll("input")].find((input) => !input.value.trim());
      const field = empty || addDomain(domain);
      field.value = domain;
      field.focus();
      updateInputs();
    };
    $("examples").append(button);
  }
  updateInputs();
}

function link(value, label = value) {
  const url = new URL(value);
  if (!["https:", "http:", "mailto:"].includes(url.protocol)) return element("span", label);
  const anchor = element("a", label);
  anchor.href = url.href;
  if (url.protocol !== "mailto:") {
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
  }
  return anchor;
}

function listSection(parent, title, items, render = (text) => element("span", text)) {
  parent.append(element("h4", title));
  if (!items.length) {
    parent.append(element("p", "Not verified"));
    return;
  }
  const list = element("ul");
  for (const item of items) {
    const li = element("li");
    li.append(render(item));
    list.append(li);
  }
  parent.append(list);
}

function leadership(card, leaders) {
  card.append(element("h4", "Leadership"));
  if (!leaders.length) {
    card.append(element("p", "Not verified"));
    return;
  }
  const wrapper = element("div");
  wrapper.className = "table-wrap";
  const table = element("table");
  const head = table.createTHead().insertRow();
  for (const label of ["Name", "Role", "Profile"]) {
    const column = element("th", label);
    column.scope = "col";
    head.append(column);
  }
  const body = table.createTBody();
  for (const leader of leaders) {
    const row = body.insertRow();
    row.insertCell().textContent = leader.name;
    row.insertCell().textContent = leader.role;
    const profile = row.insertCell();
    if (leader.linkedin_url) profile.append(link(leader.linkedin_url, "LinkedIn"));
    else profile.textContent = "Not verified";
  }
  wrapper.append(table);
  card.append(wrapper);
}

function renderResults(payload) {
  $("results").replaceChildren();
  $("result-source").textContent = payload.source === "submission" ? "Verified submission results" : "Live enrichment results";
  for (const record of payload.results) {
    const card = element("article");
    const header = element("div");
    header.className = "card-heading";
    const identity = element("div");
    const domain = element("p", record.domain);
    domain.className = "domain";
    identity.append(element("h3", record.company_name || "Company name not verified"), domain);
    const signal = element("div");
    signal.className = "signal";
    const label = record.extraction_status === "success" ? "complete" : record.extraction_status;
    const chip = element("span", label.charAt(0).toUpperCase() + label.slice(1));
    chip.classList.add("chip", label);
    const level = Math.round(record.data_confidence_score * 100);
    const meter = element("meter");
    meter.min = 0;
    meter.max = 100;
    meter.value = level;
    meter.setAttribute("aria-label", "Evidence completeness");
    signal.append(chip, element("p", `${level}% evidence completeness`), meter);
    header.append(identity, signal);
    card.append(header,
      element("h4", "Overview"), element("p", record.company_overview || "Not verified"),
      element("h4", "Ideal customer profile"), element("p", record.ideal_customer_profile || "Not verified"));
    listSection(card, "Target audience", record.target_audience);
    listSection(card, "Public emails", record.contact_emails, (email) => link(`mailto:${email}`, email));
    leadership(card, record.leadership_team);
    const details = element("details");
    details.append(element("summary", "Evidence and citations"));
    listSection(details, "Individual findings", record.finding_citations || [], (citation) => {
      const item = element("details");
      const field = citation.field.replaceAll("_", " ");
      item.append(element("summary", `${field} · ${citation.value}`));
      if (citation.quote) item.append(element("blockquote", citation.quote));
      item.append(link(citation.source_url));
      return item;
    });
    listSection(details, "Sources", record.sources, (url) => link(url));
    card.append(details);
    if (record.errors.length || record.missing_information.length) {
      const issues = element("details");
      issues.append(element("summary", "Crawl errors and missing information"));
      if (record.errors.length) listSection(issues, "Errors", record.errors);
      if (record.missing_information.length) {
        listSection(issues, "Not verified", record.missing_information.map((item) => item.replaceAll("_", " ")));
      }
      card.append(issues);
    }
    $("results").append(card);
  }
}

function showStages(job) {
  $("progress-panel").hidden = false;
  $("progress").max = job.domains.length;
  $("progress").value = job.domains.filter((entry) => ["complete", "partial", "failed"].includes(entry.stage)).length;
  $("stages").replaceChildren(...job.domains.map((entry) =>
    element("li", `${entry.domain} · ${stageLabels[entry.stage] || entry.stage}`)));
}

async function requestJSON(url, init = {}) {
  const response = await fetch(url, { ...init, signal: AbortSignal.timeout(15000) });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(data?.detail || `Service request failed (HTTP ${response.status}).`);
  return data;
}

async function watch(job, headers) {
  const endpoint = apiURL(`/api/jobs/${encodeURIComponent(job.job_id)}`);
  const stopAt = Date.now() + 115000;
  let statusData = job;
  for (;;) {
    showStages(statusData);
    if (statusData.status === "failed") throw new Error(statusData.error || "Enrichment failed.");
    if (statusData.status === "completed") return requestJSON(`${endpoint}/results`, { headers });
    if (Date.now() >= stopAt) throw new Error("The service did not finish within the expected time.");
    await new Promise((resolve) => setTimeout(resolve, 1800));
    statusData = await requestJSON(endpoint, { headers, cache: "no-store" });
  }
}

$("add").onclick = () => addDomain().focus();
$("enrichment").onsubmit = async (event) => {
  event.preventDefault();
  if (working || !enabled) return;
  const domains = [...$("domains").querySelectorAll("input")].map((input) => input.value.trim());
  const headers = $("token").value ? { Authorization: `Bearer ${$("token").value}` } : {};
  working = true;
  completedJob = null;
  $("downloads").hidden = true;
  $("progress-panel").hidden = true;
  updateInputs();
  status("Submitting research request…");
  try {
    const job = await requestJSON(apiURL("/api/enrich"), {
      method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify({ domains }),
    });
    status("Research is running. Progress appears below.");
    const results = await watch(job, headers);
    renderResults(results);
    completedJob = { id: job.job_id, headers };
    $("downloads").hidden = false;
    const usable = results.results.filter((row) => row.extraction_status !== "failed");
    if (!usable.length) status("The job finished without verified results. Review the company errors.", true);
    else if (results.results.some((row) => row.extraction_status !== "success")) {
      status("Enrichment finished with partial results. Review missing information and sources.");
    } else status("Enrichment complete.");
  } catch (error) {
    status(error.message || "The service could not complete the request.", true);
  } finally {
    working = false;
    updateInputs();
  }
};

for (const button of $("downloads").querySelectorAll("button")) {
  button.onclick = async () => {
    if (!completedJob) return;
    const { id, headers } = completedJob;
    const format = button.dataset.format;
    try {
      const response = await fetch(apiURL(`/api/jobs/${encodeURIComponent(id)}/export?format=${format}`), {
        headers, signal: AbortSignal.timeout(15000),
      });
      if (!response.ok) throw new Error("Download failed. The job may have expired.");
      const url = URL.createObjectURL(await response.blob());
      const anchor = element("a");
      anchor.href = url;
      anchor.download = `lead-enrichment-${id}.${format}`;
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      status(error.message || "The download failed.", true);
    }
  };
}

async function initialize() {
  addDomain(examples[0]);
  showExamples(examples);
  if (isPages) {
    try {
      renderResults({ source: "submission", results: await requestJSON("./sample.json") });
    } catch {
      $("result-source").textContent = "Saved submission results could not be loaded.";
    }
    if (!baseURL) {
      status("Live enrichment is unavailable until the Python backend is deployed and connected.");
      return;
    }
  }
  try {
    const health = await requestJSON(apiURL("/health"));
    capacity = health.max_domains;
    const allowed = health.allowed_domains;
    if (allowed.length && !allowed.includes($("domains").querySelector("input").value)) {
      $("domains").querySelector("input").value = allowed[0];
    }
    showExamples(allowed.length ? allowed.slice(0, 6) : health.example_domains);
    $("access").hidden = !health.access_token_required;
    $("token").required = health.access_token_required;
    enabled = health.enrichment_enabled;
    updateInputs();
    status(enabled ? "Ready to start research." : "Live enrichment is awaiting backend configuration.");
  } catch {
    status("The live backend could not be reached. Check its deployment and try again.", true);
  }
  if (!isPages) {
    try {
      renderResults(await requestJSON(apiURL("/api/results")));
    } catch {
      $("result-source").textContent = "No previous results available. Start a research job to see findings.";
    }
  }
}

initialize();
