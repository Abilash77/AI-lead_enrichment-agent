"use strict";

const $ = (id) => document.getElementById(id);
const defaults = ["postman.com", "supabase.com", "vapi.ai"];
let capacity = 3;
let working = false;

function element(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
}

function refreshFields() {
  const fields = [...$("domains").children];
  fields.forEach((field, index) => {
    field.querySelector("label").textContent = `Company domain ${index + 1}`;
    field.querySelector("button").disabled = working || fields.length === 1;
    field.querySelector("input").disabled = working;
  });
  $("add").disabled = working || fields.length >= capacity;
}

let fieldId = 0;
function addDomain(value = "") {
  const field = element("div");
  field.className = "domain-field";
  const label = element("label");
  const controls = element("div");
  controls.className = "domain-controls";
  const input = element("input");
  input.id = `domain-${++fieldId}`;
  label.htmlFor = input.id;
  input.required = true;
  input.maxLength = 253;
  input.placeholder = "company.com";
  input.value = value;
  input.spellcheck = false;
  const remove = element("button", "Remove");
  remove.className = "secondary";
  remove.type = "button";
  remove.onclick = () => {
    field.remove();
    refreshFields();
    $("domains").querySelector("input").focus();
  };
  controls.append(input, remove);
  field.append(label, controls);
  $("domains").append(field);
  refreshFields();
  return input;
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

function section(parent, title, items, render = (value) => element("span", value)) {
  parent.append(element("h4", title));
  if (!items.length) {
    parent.append(element("p", "Unavailable in the collected evidence."));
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

function renderResults(payload) {
  $("results").replaceChildren();
  $("result-source").textContent = payload.source === "submission" ? "Verified submission run" : "Latest live run";
  for (const company of payload.results) {
    const card = element("article");
    const header = element("div");
    header.className = "card-heading";
    header.append(element("h3", company.company_name || company.domain),
      element("p", `${company.extraction_status} · ${Math.round(company.data_confidence_score * 100)}% evidence completeness`));
    card.append(header, element("p", company.company_overview || "Company overview unavailable."));
    section(card, "Target audience", company.target_audience);
    section(card, "Public emails", company.contact_emails, (email) => link(`mailto:${email}`, email));
    section(card, "Leadership", company.leadership_team, (person) => {
      const line = element("span", `${person.name} · ${person.role} · `);
      line.append(person.linkedin_url ? link(person.linkedin_url, "LinkedIn") :
        document.createTextNode("LinkedIn unavailable"));
      return line;
    });
    const details = element("details");
    details.append(element("summary", "Sources and extraction details"));
    section(details, "Cited sources", company.sources, (url) => link(url));
    if (company.errors.length) section(details, "Errors", company.errors);
    if (company.missing_information.length) section(details, "Missing information",
      company.missing_information.map((name) => name.replaceAll("_", " ")));
    card.append(details);
    $("results").append(card);
  }
}

function status(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}

$("add").onclick = () => addDomain().focus();
$("enrichment").onsubmit = async (event) => {
  event.preventDefault();
  if (working) return;
  const domains = [...$("domains").querySelectorAll("input")].map((input) => input.value.trim());
  const headers = { "Content-Type": "application/json" };
  if ($("token").value) headers.Authorization = `Bearer ${$("token").value}`;
  working = true;
  refreshFields();
  $("run").disabled = true;
  $("run").textContent = "Enriching…";
  status("Collecting evidence and verifying findings. This can take up to 90 seconds.");
  try {
    const response = await fetch("/api/enrich", { method: "POST", headers, body: JSON.stringify({ domains }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Enrichment failed.");
    renderResults(data);
    status("Enrichment finished.");
  } catch (error) {
    status(error.message || "The service could not complete the request.", true);
  } finally {
    working = false;
    refreshFields();
    $("run").disabled = false;
    $("run").textContent = "Run enrichment";
  }
};

async function initialize() {
  try {
    const response = await fetch("/health");
    if (!response.ok) throw new Error();
    const health = await response.json();
    capacity = health.max_domains;
    for (const domain of (health.allowed_domains.length ? health.allowed_domains : defaults).slice(0, capacity)) {
      addDomain(domain);
    }
    $("approved").textContent = `Approved domains: ${health.allowed_domains.join(", ")}`;
    $("access").hidden = !health.access_token_required;
    $("token").required = health.access_token_required;
    $("run").disabled = !health.enrichment_enabled;
    status(health.enrichment_enabled ? "Ready to enrich." : "Live enrichment is awaiting service configuration.");
  } catch {
    status("The service did not respond. Reload to try again.", true);
  }
  try {
    const response = await fetch("/api/results");
    if (response.ok) renderResults(await response.json());
    else $("result-source").textContent = "No results available.";
  } catch {
    $("result-source").textContent = "Results could not be loaded.";
  }
}
async function initializePages() {
  $("job-panel").hidden = true;
  $("pages-caption").hidden = false;
  try {
    const response = await fetch("./sample.json");
    if (!response.ok) throw new Error("Snapshot unavailable");
    renderResults({ source: "submission", results: await response.json() });
  } catch {
    $("result-source").textContent = "Saved results could not be loaded.";
  }
}

if (document.documentElement.dataset.deployment === "pages") {
  initializePages();
} else {
  initialize();
}
